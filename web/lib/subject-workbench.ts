// SUB-R1 material workbench wire types and client.
//
// This module is UI-free so node tests can exercise the exact request shapes
// without a React renderer.  Every write carries the catalog/job revision and a
// fresh UUID4 request id; no caller can pass a bare kb_name to a global file or
// delete route.

import { readSubjectFailure, SubjectActionError, SubjectRequest } from "@/lib/subject-results";
import type {
  DocumentPairAlignmentUnit,
  DocumentPairAlignmentView,
  DocumentPairPlanResult,
  DocumentPairSaveResult,
  DocumentPairSourcesView,
  DocumentPairView,
  DocumentFusionJob,
  DocumentFusionView, FusionChange, FusionBatchResult,
  DocumentFusionProvenance,
  DocumentRepairPlan,
  DocumentQualityJob,
  MaterialQualityView,
} from "@/lib/subject-document-pairs";
import {
  validateQueryPage,
  type Budget,
  type BudgetDefault,
  type BudgetSettings,
  type CourseTreeView,
  type MaterialLearningMeta,
  type MaterialSemanticsOverview,
  type QueryFilters,
  type QueryMode,
  type QueryPage,
} from "@/lib/subject-learning";

export const SUBJECT_META_CHANGED_EVENT = "subject-materials-meta-changed";
export const SUBJECT_MATERIAL_CHANGED_EVENT = "subject-material-changed";

export const MATERIAL_KINDS = [
  "textbook",
  "ppt",
  "assignment",
  "past_exam",
  "board",
  "lecture",
  "other",
] as const;

export type MaterialKind = (typeof MATERIAL_KINDS)[number];

export const MATERIAL_KIND_LABEL_KEYS: Record<MaterialKind, string> = {
  textbook: "subjectWorkbench.kindTextbook",
  ppt: "subjectWorkbench.kindPpt",
  assignment: "subjectWorkbench.kindAssignment",
  past_exam: "subjectWorkbench.kindPastExam",
  board: "subjectWorkbench.kindBoard",
  lecture: "subjectWorkbench.kindLectureNotes",
  other: "subjectWorkbench.kindOther",
};

export type MaterialView = {
  material_id: string;
  subject_id: string;
  revision: string;
  filename: string;
  display_name?: string;
  kind: MaterialKind;
  representation: "document" | "recording" | "raw_transcript" | "cleaned_transcript" | "lecture_signals";
  sha256: string;
  size_bytes: number;
  mime_type: string;
  kb_name: string | null;
  lecture_id: string | null;
  origin_material_id: string | null;
  index_state:
    | "not_indexed"
    | "queued"
    | "indexing"
    | "indexed"
    | "failed"
    | "stale"
    | "empty";
  active_job_id: string | null;
  deleted: boolean;
  exam_year: number | null;
  term: string | null;
  created_at: string;
  updated_at: string;
  presentation?: MaterialPresentation;
  learning?: MaterialLearningMeta | null;
};

export type MaterialPresentation = {
  display_name: string | null;
  note: string;
  meta_revision: string;
  item: {item_id: string; title: string; kind: MaterialKind; position?: number} | null;
};

export type MaterialItemMember = {
  material_id: string;
  kind: MaterialKind;
  filename: string;
  display_name: string | null;
  revision: string;
};

export type MaterialItemView = {
  item_id: string;
  kind: MaterialKind;
  title: string;
  note: string;
  revision: string;
  position: number;
  members: MaterialItemMember[];
  missing_member_ids: string[];
  missing_count: number;
  created_at: string;
  updated_at: string;
};

export type MaterialItemResult = {
  item: MaterialItemView;
  meta_revision: string;
  duplicate?: boolean;
  removed_from_item_ids?: string[];
};

export type PreviewBlock = {
  kind?: "formula";
  id: string;
  text: string;
  page: number | null;
  slide: number | null;
  section: string | null;
  parser_position: Record<string, unknown> | null;
  char_range: {start: number; end: number; unit: "codepoint"} | null;
  quality_status: string;
  quality_reason: string;
  source_block_id: string | null;
  source_range: {start: number; end: number; unit: "codepoint"} | null;
  mapping: "exact" | "user_edited_unlocated" | "quality_region";
};

export type TextBlockEdit = {
  id?: string | null;
  text: string;
  source_block_id?: string | null;
};

export type MaterialTextSaveResult = {
  material_id: string;
  material_revision: string;
  text_revision: string;
  effective_text_signature: string;
  origin: string;
  user_edited: boolean;
  restored_from_auto?: boolean;
  reindex_required: boolean;
  study_rebuild_required: boolean;
  total_blocks: number;
  total_chars: number;
  state_revision: string;
  duplicate: boolean;
  update_intent_id?: string | null;
  update_status?: "not_requested" | "pending" | "queued" | "succeeded" | "failed" | "stale" | "skipped" | "superseded";
  update?: UpdateIntentView | null;
};

export type UpdateIntentView = {
  intent_id: string;
  material_id: string;
  text_revision: string;
  kind: string;
  status: "pending" | "queued" | "succeeded" | "failed" | "stale" | "skipped" | "superseded";
  job_id: string | null;
  job_status: string | null;
  error_code: string | null;
  retryable: boolean;
  attempts: number;
  revision: string;
  updated_at: string | null;
  duplicate?: boolean;
};

export type ItemTextSaveResult = {
  item_id: string;
  item_revision: string;
  preview_revision: string;
  members: {material_id: string; text_revision: string; effective_text_signature: string}[];
  reindex_required: boolean;
  study_rebuild_required: boolean;
  state_revision: string;
  duplicate: boolean;
};

export type VisualReviewSelection = { mode: "selected" | "all_problems" | "failed"; pages: number[]; occurrenceId?: string };

export type PdfPageCandidateSummary = {
  candidate_id: string;
  source_kind: "page_ocr" | "document_parse" | "document_visual" | string;
  quality: string;
  review_required: boolean;
  source_status: "verified" | "historical" | string;
  risk?: string;
  document_review?: boolean;
  ambiguous: boolean;
  expected_page_review_revision: string;
};

export type DocumentPageCandidate = PdfPageCandidateSummary & {
  material_id: string;
  page: number;
  generation: string;
  source_sha256: string;
  artifact_sha256: string | null;
  blocks_sha256: string;
  blocks: PreviewBlock[];
  text: string;
  reason: string | null;
  historical: boolean;
};

export type DocumentCurrentVersion = {
  origin: string;
  published: boolean;
  review_state: string;
  parse_revision: string | null;
  text: string;
  blocks_digest: string;
};

export type DocumentRegionCandidate = {
  job_id: string; target_id: string; candidate_id: string; input_sha256: string | null;
  occurrence_id: string | null; text: string | null; adopted: boolean; status: string;
  diagnostic_code: string | null; width: number | null; height: number | null; render_source: string;
};

export type RecoveredPageReadings = {
  merge_id?: string|null;
  page: number;
  additions: string[];
  readings: {candidate_id: string; source: {kind: string; model: string; scope: string}; text: string; blocked?: boolean; status?: string}[];
};

export type ExamRowAction = "adopt_exam_row" | "edit_exam_row" | "revoke_exam_row" | "replace_exam_row"
  | "ignore_exam_row" | "restore_exam_row";
export type ExamRow = {
  id: string; page: number; order: number; question: string;
  role: "stem" | "subquestion" | "choice" | "working" | "answer" | "unknown";
  script: "print" | "handwriting" | "unknown";
  text: string; bbox: number[] | null; context_bbox: number[];
  evidence: {receipt_sha256: string; image_sha256: string; model: string}[];
};
export type ExamAttribution = Pick<ExamRow, "question" | "role" | "script">;
export type ExamComparisonGroup = {
  group_id: string; kind: string; confidence: "verified" | "possible" | "ambiguous" | string;
  basis: string; row_ids: string[]; layout_block_id?: string | null; reason?: string;
  layout_receipt_sha256?: string; layout_block_index?: number; readonly?: boolean;
};
export type ExamComparisonConflict = {
  conflict_id: string; kind: string; row_ids: string[]; layout_block_id?: string | null;
  row_term?: string; layout_term?: string; resolved_by_row_id?: string | null; reason?: string;
};
export type ExamLayoutBlock = {
  id: string; text: string; bbox: number[]; block_index: number; label: string;
  receipt_sha256: string; source_sha256?: string | null; provider: string;
  provenance: Record<string, unknown>; scope: string; readonly: boolean;
};
export type ExamComparison = {
  version: string; source_sha256: string; page: number; readonly: boolean;
  rows: (ExamRow & {
    adoption?: {block_id?: string; applied?: string; attribution?: ExamAttribution; page?: number; bbox?: number[] | null; evidence?: ExamRow["evidence"]} | null;
    scope?: {kind: string; page: number; bbox?: number[] | null; context_bbox?: number[] | null};
  })[];
  layout_blocks: ExamLayoutBlock[];
  groups: ExamComparisonGroup[];
  conflicts: ExamComparisonConflict[];
  warnings: {code: string; row_id?: string; reason?: string; layout_block_ids?: string[]}[];
};
export type ExamScopePending = {
  row_id?: string | null; layout_block_id?: string | null; question?: string; role?: string;
  script?: string; text?: string; page: number; bbox?: number[] | null; precision?: string;
  reason: string; conflict_ids?: string[];
};
export type ExamReviewScope = {
  version: string; scope_id: string; kind: string; page: number; source_sha256: string;
  material_revision: string; parse_revision?: string | null; text_revision: string;
  evidence_digest: string; page_review_revision: string; confirmed_row_ids: string[];
  excluded_row_ids: string[]; pending: ExamScopePending[]; coverage: "partial" | "complete" | string;
  partial: boolean; confirmed_at: string;
};
export type ExamAnswerEligibility = {
  answer_eligible: boolean; reason: string; question: string; role: string; script: string;
  scope_id?: string | null; conflict_ids: string[]; evidence: ExamRow["evidence"];
  page?: number | null; bbox?: number[] | null; adopted: boolean;
};
export type DocumentPageUnit = {
  exam_attributions?: Record<string, ExamAttribution>;
  exam_rows?: ExamRow[];
  exam_comparison?: ExamComparison | null;
  exam_decisions?: Record<string, string>;
  exam_ignored_row_ids?: string[];
  exam_decision_history?: {action: string; at: string; row_id: string; from_block_id?: string | null; to_block_id?: string | null; applied: string}[];
  exam_answer_eligibility?: Record<string, ExamAnswerEligibility>;
  review_scope?: ExamReviewScope | null;
  scope_coverage?: "partial" | "complete" | string | null;
  scope_pending?: ExamScopePending[];
  scope_current?: boolean;
  exam_confirmed_blocks?: {id: string; text: string}[];
  exam_pending_blocks?: {id: string; text: string}[];
  confirmed_text?: string;
  printed_draft?: {
    version: string; status: string; complete: boolean; text: string; revision: string;
    source_sha256: string; material_id: string; page: number; note?: string;
    questions: {question: string; block_indexes: number[]; rows: {row_id: string; text: string; block_index: number; bbox?: number[] | null; context_bbox?: number[] | null; evidence: {receipt_sha256: string; image_sha256: string; model: string}[]}[]}[];
    blocks: {id: string; text: string; page: number; source_block_id: string; source_refs: unknown[]; paddle_provenance?: Record<string, unknown>}[];
    warnings: Record<string, unknown>[];
  };
  recovered_readings?: RecoveredPageReadings;
  candidate_reversible?: boolean;
  selected_candidate_id?: string | null;
  regional_candidates?: DocumentRegionCandidate[];
  member_material_id?: string;
  member_filename?: string;
  repair_marked?: boolean;
  legacy_review?: boolean;
  unit_id: string;
  page: number | null;
  slide: number | null;
  locator: {kind: "page" | "slide"; page: number | null; slide: number | null};
  source_facts: {has_text: boolean | null; has_visual: boolean | null; has_visible_content: boolean | null; content_kind: string; source_known: boolean | null};
  parse_revision: string | null;
  current_version?: DocumentCurrentVersion;
  candidate_summary?: PdfPageCandidateSummary | null;
  candidate_unavailable?: boolean;
  candidate?: DocumentPageCandidate;
  formula_objects?: {
    expected: number; resolved: number; unresolved: number; matched?: number; inventory_complete?: boolean;
    extractor_version?: string;
    objects: {occurrence_id: string; slide: number; shape_path?: string; kind: string; status: string;
      alignment?: string; order?: number; source_block_ids?: string[]; reason?: string | null; decoder_version?: string; render_text?: string; preview_ref?: string | null;
      mtef_version?: number | null; source_sha256?: string; payload_digest?: string}[];
  };
  parse_blocks: PreviewBlock[];
  current_blocks: PreviewBlock[];
  formal_published?: boolean;
  draft_visible?: boolean;
  selection?: {
    block_ids?: string[];
    mode?: string;
    reason?: string;
    relations?: Record<string, unknown>[];
    repairs?: Record<string, unknown>[];
  };
  review_blocks: {id: string; text: string; source_block_id?: string | null}[];
  text: string;
  status: "recognized" | "needs_review" | "missing" | "unprocessed" | "empty" | "unknown" | "confirmed" | "excluded" | string;
  review_state: "unreviewed" | "confirmed" | "excluded" | string;
  review_revision: string;
  origin: string;
  auto_quality: {status: string | null; reason: string | null; risk: string | null; review_state: string | null};
  published: boolean;
  fact_eligible: boolean;
  index_status: string;
};

export type DocumentPreview = {
  preview_version?: string;
  formula_objects?: {available: boolean};
  parse_identity: string;
  material_id: string;
  filename: string;
  display_name: string | null;
  material_revision: string;
  source_sha256: string;
  parse_revision: string | null;
  effective_text_revision: string;
  effective_text_signature: string;
  review_revision: string;
  origin: string;
  user_edited: boolean;
  total: number | null;
  known_pages: number[];
  units: DocumentPageUnit[];
  next_cursor: string | null;
  total_units: number;
  limit: number;
  coverage_complete: boolean;
  quality: string;
  quality_reason: string;
  page_reviews_revision: string;
};

export type ItemDocumentPreview = {
  preview_version?: string;
  item_id: string;
  item_revision: string;
  members: (Pick<DocumentPreview, "material_id" | "filename" | "material_revision" | "source_sha256" | "parse_revision" | "effective_text_revision" | "effective_text_signature" | "review_revision" | "parse_identity">)[];
  units: DocumentPageUnit[];
  total_units: number;
  next_cursor: string | null;
};

export type PageReviewResult = {
  material_id: string;
  material_revision: string;
  source_sha256: string;
  parse_revision: string | null;
  effective_text_revision: string;
  effective_text_signature: string;
  review_revision: string;
  page_review_revision: string;
  locator: {page: number | null; slide: number | null};
  action: "confirm" | "edit_and_confirm" | "exclude" | "adopt_candidate" | "adopt_region" | "revoke_candidate" | ExamRowAction;
  status: "confirmed" | "excluded";
  selected_candidate_id?: string | null;
  page_text: string;
  fact_eligible: boolean;
  index_status: string;
  review_scope?: ExamReviewScope | null;
  scope_coverage?: string | null;
  pending?: ExamScopePending[];
  accept_partial?: boolean;
  duplicate: boolean;
};

export type FormulaReviewLine = {
  line_id: string; order: number; column: number; bbox: number[]; bbox_pt: number[];
  baseline: number; raw_text: string; native_text: string; render_text: string;
  condition: {lower: number | null; upper: number | null; left_closed: boolean; right_closed: boolean};
  value: string | null; fraction: Record<string, unknown> | null; note: Record<string, string> | null;
  visual_text: string | null; alignment: string; agreement: string;
  decision: "keep" | "replace" | "exclude" | "unresolved";
  default_decision: "keep" | "replace" | "exclude" | "unresolved";
  display_text: string;
  evidence: Record<string, unknown>[];
};

export type FormulaReviewPage = {
  page: number; formula_review_revision: string; line_count: number; jump_count: number;
  unresolved_count: number; block_ids: string[]; prefix: string; lines: FormulaReviewLine[];
  provenance: Record<string, unknown>;
};

export type MaterialTextPreview = {
  neighbor_blocks?: Partial<Record<"previous" | "next", Pick<SourceRef, "block_id" | "material_revision" | "text_revision"> & {page: number | null}>> | null;
  textbook_confirmation?: {
    eligible_blocks: number; eligible_pages: number; available_pages: number[];
    sections: {start: number; end: number; title: string}[];
    source_conflicts: Record<string, {page: number; read: string; native: string}>;
    omitted: {page: number | null; code: string}[];
    formula_reviews?: FormulaReviewPage[];
    formula_review_digest?: string | null;
  } | null;
  current_parse_revision?: string | null;
  material_id: string;
  filename: string;
  display_name: string | null;
  kind: MaterialKind;
  text_revision: string;
  effective_text_signature: string;
  origin: string;
  quality: string;
  quality_reasons: string[];
  quality_pages: ParsedPageQuality[];
  quality_summary: {page_count?: number; needs_review_pages?: number[]; warning_pages?: number[]; empty_pages?: number[]};
  user_edited: boolean;
  edit_available: boolean;
  stale_user_revision: boolean;
  stale_text_revision: string | null;
  read_only_reason: string | null;
  blocks: PreviewBlock[];
  next_cursor: string | null;
  total_blocks: number;
  total_chars: number;
  status: "available" | "unavailable";
  material_revision?: string;
  formula_review_revision?: string | null;
  formal_published?: boolean;
  draft_visible?: boolean;
  quality_review?: MaterialQualityView;
};

export type ItemPreviewMember = {
  material_id: string;
  material_revision: string;
  filename: string;
  display_name: string | null;
  kind: MaterialKind;
  text_revision: string;
  effective_text_signature: string;
  status: "available" | "unavailable" | "missing";
  quality: string;
  quality_reasons: string[];
  origin: string;
  user_edited: boolean;
  edit_available: boolean;
  stale_user_revision: boolean;
  via_material_id: string | null;
  read_only_reason: string | null;
};

export type ItemPreviewSection = {
  material_id: string;
  display_name: string | null;
  filename: string;
  kind: MaterialKind;
  text_revision: string;
  effective_text_signature: string;
  origin: string;
  quality: string;
  quality_reasons: string[];
  user_edited: boolean;
  edit_available: boolean;
  stale_user_revision: boolean;
  read_only_reason: string | null;
  status: "available" | "unavailable" | "missing";
  blocks: PreviewBlock[];
  placeholder: boolean;
  placeholder_reason: string | null;
};

export type ItemTextPreview = {
  item_id: string;
  item_revision: string;
  title: string;
  note: string;
  kind: MaterialKind;
  preview_revision: string;
  members: ItemPreviewMember[];
  missing_member_ids: string[];
  sections: ItemPreviewSection[];
  next_cursor: string | null;
  total_blocks: number;
  total_chars: number;
  total_units: number;
  edit_available: boolean;
  read_only_reason: string | null;
};

export type Coverage = {
  processed: number;
  successful: number;
  failed: number;
  unprocessed: number;
  unsupported: number;
  total: number;
  state: "complete" | "partial" | "failed" | "not_started";
  windows_attempted?: number;
  windows_succeeded?: number;
  windows_failed?: number;
  windows_unprocessed?: number;
  windows_planned?: number;
  windows_expanded?: number;
  leaves_attempted?: number;
  leaves_succeeded?: number;
  leaves_failed?: number;
  leaves_unprocessed?: number;
  excluded_count?: number;
  scope?: string;
};

export type { Budget, BudgetDefault, BudgetSettings } from "@/lib/subject-learning";

export type BudgetSummary = {
  status: "active" | "completed" | "closed" | "exhausted" | string;
  budget: Budget;
  attempt_count: number;
  wire_calls: number;
  active_concurrency: number;
  reserved_input_tokens: number;
  reserved_output_tokens: number;
  estimated_input_tokens: number | null;
  estimated_output_tokens: number | null;
  estimate_source: string;
  actual_input_tokens: number | null;
  actual_output_tokens: number | null;
  actual_reasoning_tokens: number | null;
  actual_usage_complete: boolean;
  unknown_usage_attempts: number;
  cache_reused: number;
  remaining: {
    wire_calls: number | null;
    input_tokens: number | null;
    output_tokens: number | null;
    concurrency: number;
  };
  stop_reason: {code: string; action: string; message: string} | null;
};

export type JobView = {
  index_state?: "not_built" | "needs_update" | string;
  job_id: string;
  subject_id: string;
  revision: string;
  kind: "retrieval_index" | "lecture_clean" | "lecture_emphasis" | "lesson_emphasis" | "study_index" | "page_reprocess" | "document_parse" | "document_prepare" | "document_visual";
  status: "queued" | "running" | "completed" | "failed" | "cancelled" | "interrupted";
  phase: string;
  progress: { processed: number; total: number; unit: "files" | "blocks" | "windows" };
  source_revision: string;
  source_set: { material_id: string; material_revision: string; sha256: string }[];
  target_material_ids?: string[];
  error: { code: string; message: string; retryable: boolean } | null;
  retryable: boolean;
  can_retry: boolean;
  can_cancel: boolean;
  cancel_requested: boolean;
  attempt: number;
  created_at: string;
  updated_at: string;
  coverage: Coverage | null;
  diagnostics: WindowDiagnostic[];
  diagnostics_overflow: number;
  stop_reason: {code: string; action: string; message: string} | null;
  budget: BudgetSummary | null;
  document?: DocumentJobInfo;
  base_parse_summary?: {finished:boolean; ready:number; partial:number; failed:number; unsupported:number; unprocessed:number};
  auto_repair?: DocumentAutoRepair | null;
};

export type PipelineStageView = {
  stage: "document_parse" | "document_visual" | "quality" | "publish" | "retrieval_index" | "study_index" | "review";
  status: "queued" | "running" | "skipped" | "blocked_configuration" | "awaiting_review" | "budget_exhausted" | "failed" | "completed";
  reason: string | null;
  started_at: string | null;
  finished_at: string | null;
};

export type PipelineRunView = {
  run_id: string;
  revision: string;
  material_ids: string[];
  status: "queued" | "running" | "awaiting_review" | "budget_exhausted" | "partial" | "completed" | "failed" | "cancelled" | "blocked_configuration";
  stages: PipelineStageView[];
  snapshot: { text_revisions: Record<string, string>; generation_id: string | null };
  policy: { auto_publish: boolean; auto_extract: boolean; policy_revision: string };
  child_job_refs: { stage: string; job_id: string; kind: string }[];
  checkpoint: { completed_steps: string[]; failed_steps: string[]; last_step: string | null; updated_at: string };
  progress: { completed: number; total: number };
};

export type PublicationOmittedUnit = {
  unit_id: string;
  code: string;
  page: number | null;
  slide: number | null;
};

export type MaterialPublication = {
  material_id: string;
  text_revision: string | null;
  source_sha256: string;
  material_revision: string;
  eligible_units: string[];
  omitted_units: PublicationOmittedUnit[];
  auto_published: boolean;
  candidate_only: boolean;
  reason: string | null;
  generation_id: string;
  pointer_revision: string;
  /** False when the published generation no longer matches current source/text. */
  current?: boolean;
};

export function materialJobIsCurrent(
  material: Pick<MaterialView, "material_id" | "revision">,
  job: Pick<JobView, "source_set" | "target_material_ids"> | null | undefined,
): boolean {
  if (job?.target_material_ids && !job.target_material_ids.includes(material.material_id)) return false;
  return Boolean(job?.source_set.some(source => source.material_id === material.material_id
    && source.material_revision === material.revision));
}

export function materialPublicationIsCurrent(
  material: Pick<MaterialView, "material_id" | "revision">,
  publication: Pick<MaterialPublication, "material_id" | "material_revision" | "current"> | null | undefined,
): boolean {
  return Boolean(publication && publication.current !== false
    && publication.material_id === material.material_id
    && publication.material_revision === material.revision);
}

export type MaterialPrimaryState =
  | "not_indexed"
  | "processing"
  | "available"
  | "partial"
  | "awaiting_review"
  | "blocked_configuration"
  | "failed";

export function materialPrimaryState(
  material: Pick<MaterialView, "index_state" | "revision"> & Partial<Pick<MaterialView, "material_id">>,
  job?: (Pick<JobView, "status" | "error"> & Partial<Pick<JobView, "source_set" | "target_material_ids">>) | null,
  publication?: Pick<
    MaterialPublication,
    "candidate_only" | "auto_published" | "omitted_units" | "material_revision" | "current"
  > | null,
): MaterialPrimaryState {
  if (material.material_id && job?.source_set && !materialJobIsCurrent(
    {material_id: material.material_id, revision: material.revision}, {source_set: job.source_set, target_material_ids: job.target_material_ids},
  )) job = null;
  const code = job?.error?.code ?? "";
  if (material.index_state === "queued" || material.index_state === "indexing"
      || job?.status === "queued" || job?.status === "running") return "processing";
  const currentPublication = publication?.material_revision === material.revision
    ? publication
    : null;
  if (currentPublication?.current === false) return "awaiting_review";
  if (currentPublication?.candidate_only) return "awaiting_review";
  if (code === "workbench_document_review_required") return "awaiting_review";
  if (code === "workbench_document_blocked") return "blocked_configuration";
  if (job?.status === "failed" || job?.status === "interrupted") return "failed";
  if (currentPublication?.auto_published && currentPublication.omitted_units.length > 0) return "partial";
  if (material.index_state === "indexed") return "available";
  if (material.index_state === "failed" || material.index_state === "stale") return "failed";
  return "not_indexed";
}

export type DocumentEngineRequest = {
  engine: "text_only" | "mineru" | "vision" | "deepseek";
  backend_mode: "builtin" | "cloud" | "local" | "model";
  model_version: "pipeline" | "vlm" | "text_recognition" | "rich_layout_recognition" | null;
  language: string;
  is_ocr: boolean;
  enable_formula: boolean;
  enable_table: boolean;
  parser_signature: string;
  adapter_version: string;
  normalizer_version: string;
  quality_version: string;
};

export type DocumentCapabilityOption = {
  option_id: string;
  label: string;
  request: DocumentEngineRequest;
  formats: string[];
  available: boolean;
  reason: string;
  scope: "all" | "all_or_pages" | "single_unit";
};

export type DocumentPolicy = {
  schema_version: number;
  revision: string;
  auto_repair_after_parse: boolean;
  updated_at: string | null;
};

export type DocumentAutoRepair = {
  version: number;
  enabled: boolean;
  policy_revision: string;
  status: string;
  reason: string;
  primary_parse_revision: string | null;
  primary_artifact_sha256: string | null;
  repair_job_id: string | null;
  repaired_candidate_parse_revision: string | null;
  target_count: number;
  succeeded: number;
  failed: number;
  unsupported: number;
  unprocessed: number;
  budget_ref: Record<string, unknown> | null;
  diagnostics?: {material_id:string; filename?:string; detail?:string; reason?:string; targets:{page:number|null;reason:string}[]}[];
  recovery_reason?: string;
  child_jobs?: {material_id: string; job_id: string; status: string}[];
};

export type DocumentVisualLimits = {
  max_targets: number | null;
  max_calls: number | null;
  max_output_tokens_per_call: number | null;
  max_reserved_output_tokens: number | null;
  max_timeout_seconds: number;
  max_long_edge: number;
  max_input_bytes: number;
  max_concurrency: number;
};

export type DocumentVisualModel = {
  output_limit?: number | null;
  service: "vision";
  profile_id: string;
  profile_name: string;
  model_id: string;
  model_name: string;
  model: string;
  binding: string;
  vision: boolean;
  fingerprint: string;
  availability: {available: boolean; reason: string};
};

export type DocumentCapabilities = {
  schema_version: number;
  options: DocumentCapabilityOption[];
  desired_engine_request: DocumentEngineRequest | null;
  max_pages: number | null;
  max_blocks: number;
  max_text_codepoints: number;
  max_asset_bytes: number;
  max_asset_total_bytes: number;
  page_ranges: {pdf: string; pptx: string; image: string};
  visual_remediation: {
    available: boolean;
    reason: string;
    models: DocumentVisualModel[];
    limits: DocumentVisualLimits;
  };
};

export type DocumentCandidateSummary = {
  parse_revision: string;
  artifact_sha256: string;
  quality: string;
  coverage: {total: number | null; complete: boolean};
  created_at: string;
  job_id: string;
  engine: string;
  backend_mode: string;
  model_version: string | null;
  scope: "all" | "pages" | "visual";
  pages: number[];
  cache_hit: boolean;
  fallback_used: boolean;
  adopted: boolean;
  visual?: boolean;
  visual_artifact_sha256?: string | null;
  visual_partial?: boolean;
  edited?: boolean;
  model_name?: string | null;
};

export type DocumentReuseDecision = {
  operation: string;
  action: "reuse" | "viewable" | "re_evaluate" | "pages_repair" | "reparse" | "ambiguous" | "source_changed" | "unavailable" | string;
  reason_code: string;
  source_sha256: string | null;
  actual_engine: string | null;
  desired_engine: string | null;
  actual_quality_version: string;
  evaluated_quality_version: string;
  quality_version_current: boolean;
  can_view: boolean;
  can_reuse: boolean;
  requires_reparse: boolean;
  requires_local_reevaluation: boolean;
  requires_page_repair: boolean;
  problem_pages: number[];
  missing_pages: number[];
  coverage_total: number | null;
  coverage_complete: boolean;
  source_unit_count: number | null;
};

export type DocumentStatus = {
  material_id: string;
  material_revision: string;
  status: string;
  current_parse_revision: string | null;
  actual_engine: string | null;
  actual_backend_mode: string | null;
  actual_model_version: string | null;
  desired_engine: string | null;
  desired_backend_mode: string | null;
  desired_model_version: string | null;
  settings_match: boolean;
  needs_reparse: boolean;
  legacy_state: string | null;
  selection_error: string | null;
  has_manual_text: boolean;
  manual_text_revision: string | null;
  quality: {state: string; reason: string};
  coverage: DocumentCoverage;
  issues: DocumentIssue[];
  document_state_revision: string;
  reuse?: DocumentReuseDecision;
  format_support?: {kind: string; direct_page_ocr: boolean; next_action: string; reason: string};
  effective_text_revision: string;
  effective_text_signature: string;
  effective_text_origin: string;
  source_sha256: string;
  source_suffix: string;
  recent_candidates: DocumentCandidateSummary[];
  allowed_actions: string[];
};

export type DocumentVisualUsage = {
  model_calls: number;
  cache_hits: number;
  actual_input_tokens: number | null;
  actual_output_tokens: number | null;
  actual_total_tokens: number | null;
  actual_reasoning_tokens: number | null;
  actual_cached_input_tokens: number | null;
  known_input_tokens: number;
  known_output_tokens: number;
  missing_usage_calls: number;
  usage_complete: boolean;
  reserved_output_tokens: number;
  new_model_calls?: number;
  derived_edit?: boolean;
};

export type DocumentVisualAttempt = {
  attempt_id: string;
  page: number;
  reserved_output_tokens: number;
  request_started: boolean;
  actual_input_tokens: number | null;
  actual_output_tokens: number | null;
  actual_reasoning_tokens?: number | null;
  actual_cached_input_tokens?: number | null;
  usage_complete: boolean;
  finish_reason: string | null;
  cache_hit: boolean;
  error_code: string | null;
  target_status?: string | null;
};

export type DocumentVisualTarget = {
  page: number;
  bbox: number[] | null;
  mode: "page" | "region";
  requested_asset_id: string | null;
  input_asset_id: string;
  input_sha256: string;
  width: number;
  height: number;
  status: string;
  error_code: string | null;
  truncated: boolean;
};

export type DocumentVisualComparison = {
  page: number;
  mode: string;
  base: string;
  candidate: string;
  conflicts: {kind: string}[];
};

export type DocumentVisualProvenance = {
  profile_id: string;
  profile_name: string;
  model_id: string;
  model_name: string;
  model: string;
  binding: string;
  fingerprint: string;
  visual_artifact_sha256: string;
  base_parse_revision: string;
  base_artifact_sha256: string;
  parent_parse_revision: string;
  parent_visual_artifact_sha256: string | null;
  partial: boolean;
  edited_pages: number[];
  edit: {actor_id?: string; request_id?: string; created_at?: string} | null;
  targets: DocumentVisualTarget[];
  comparisons: DocumentVisualComparison[];
  usage: DocumentVisualUsage;
  attempts: DocumentVisualAttempt[];
  budget: Partial<DocumentVisualLimits> & Record<string, unknown>;
};

export type DocumentVisualJobTarget = {
  page: number;
  bbox: number[] | null;
  asset_id: string | null;
  mode: "page" | "region";
  status?: string;
  cache_reused?: boolean;
  diagnostic_code?: string | null;
  target_id?: string;
};

export type DocumentJobInfo = {
  kind?: "document_visual";
  material_id: string;
  scope: "all" | "pages" | "visual";
  pages: number[];
  engine: string;
  backend_mode: string;
  model_version: string | null;
  force: boolean;
  allow_fallback: boolean;
  candidate_parse_revision: string | null;
  candidate_artifact_sha256: string | null;
  candidate_quality: string | null;
  candidate_coverage: {total: number | null; complete: boolean; recognized: number; unprocessed: number; failed: number; unsupported: number} | null;
  cache_hit: boolean;
  fallback_used: boolean;
  usage: {
    parse_calls?: number;
    cache_hits?: number;
    fallback_calls?: number;
    model_calls?: number;
    actual_input_tokens?: number | null;
    actual_output_tokens?: number | null;
    actual_total_tokens?: number | null;
    actual_reasoning_tokens?: number | null;
    actual_cached_input_tokens?: number | null;
    known_input_tokens?: number;
    known_output_tokens?: number;
    missing_usage_calls?: number;
    usage_complete?: boolean;
    reserved_output_tokens?: number;
  };
  renderer: string | null;
  page_count: number;
  base_parse_revision?: string;
  base_artifact_sha256?: string;
  model?: {
    profile_id: string;
    profile_name: string;
    model_id: string;
    model_name: string;
    model: string;
    binding: string;
    fingerprint: string;
  };
  targets?: DocumentVisualJobTarget[];
  selection?: {version?: number; mode?: string; prior_job_id?: string | null; force?: boolean; target_count?: number};
  target_summary?: Record<string, number>;
  stop_reason?: {code?: string; message?: string; action?: string} | null;
  auto_repair?: DocumentAutoRepair | null;
  budget?: Partial<DocumentVisualLimits> & Record<string, unknown>;
  attempts?: DocumentVisualAttempt[];
  visual_partial?: boolean;
  edited?: boolean;
};

export type DocumentIssue = {
  code: string;
  severity: "info" | "warning" | "error";
  page: number | null;
  slide: number | null;
  block_ids: string[];
  evidence_kind: "deterministic" | "heuristic" | "comparison";
};

export type DocumentCoverage = {
  total: number | null;
  complete: boolean;
  units: {page: number | null; slide: number | null; state: string}[];
};

export type DocumentRecognitionBlock = {
  block_id: string;
  order: number;
  kind: "text" | "heading" | "list" | "table" | "formula" | "image" | "chart" | "unknown";
  text: string;
  page: number | null;
  slide: number | null;
  bbox: number[] | null;
  source_block_ids: string[];
  asset_ids: string[];
  formula_source: "native_omml" | "parser" | "vision" | "none";
  issues: DocumentIssue[];
  review: "unreviewed" | "confirmed" | "rejected";
};

export type DocumentSourceUnit = {
  page?: number;
  slide?: number;
  state: string;
  asset_id: string | null;
  renderer: string;
};

export type DocumentCandidate = {
  schema_version: number;
  parse_revision: string;
  material_id: string;
  material_revision: string;
  source_sha256: string;
  artifact_sha256: string;
  base_parse_revision: string | null;
  original_pages: number[];
  engine: string;
  backend_mode: string;
  model_version: string | null;
  quality: string;
  coverage: DocumentCoverage;
  issues: DocumentIssue[];
  issues_overflow: number;
  review_required_codes: string[];
  warnings_retained: string[];
  blocks: DocumentRecognitionBlock[];
  total_blocks: number;
  next_cursor: string | null;
  assets: {asset_id: string; sha256: string; mime_type: string; bytes: number}[];
  source_units: DocumentSourceUnit[];
  renderer: string;
  adopted: boolean;
  current_parse_revision: string | null;
  document_state_revision: string;
  reuse?: DocumentReuseDecision;
  format_support?: {kind: string; direct_page_ocr: boolean; next_action: string; reason: string};
  effective_text_revision: string;
  effective_text_signature: string;
  user_edited: boolean;
  visual: DocumentVisualProvenance | null;
  visual_suggestions: {page: number; reasons: string[]}[];
};

export type DocumentParseResult = {
  job: JobView;
  duplicate: boolean;
};

export type DocumentAdoptResult = {
  adopted: boolean;
  reason: string | null;
  material_id: string;
  parse_revision: string;
  candidate_artifact_sha256: string;
  visual_artifact_sha256: string | null;
  effective_text_revision: string;
  effective_text_signature: string;
  warnings_retained: string[];
  reindex_required: boolean;
  study_rebuild_required: boolean;
  document_state_revision: string;
  user_edited: boolean;
  duplicate: boolean;
  update_intent_id?: string | null;
  update_status?: "not_requested" | "pending" | "queued" | "succeeded" | "failed" | "stale" | "skipped" | "superseded";
  update?: UpdateIntentView | null;
};

export type WindowDiagnostic = {
  material_id: string;
  window_id: string;
  attempt: number;
  code: string;
  rule: string;
  retryable: boolean;
  action: string;
  input_chars: number;
  requested_output_tokens: number;
  finish_reason: string | null;
  completion_tokens: number | null;
};

export type LectureOrigin = "asr" | "paste" | "legacy";
export type LectureImportState =
  | "not_imported"
  | "saved"
  | "queued"
  | "indexing"
  | "indexed"
  | "failed"
  | "stale";

export type LectureView = {
  lecture_id: string;
  subject_id: string;
  revision: string;
  title: string;
  origin: LectureOrigin;
  asr_job_id: string | null;
  file_index: number | null;
  raw_revision: string;
  raw_sha256: string;
  clean_revision: string | null;
  import_state: LectureImportState;
  imported_material_id: string | null;
  created_at: string;
  updated_at: string;
  legacy_source_id: string | null;
};

export type LectureSource = {
  source_id: string;
  origin: "asr" | "legacy";
  title: string;
  file_name: string;
  asr_job_id: string | null;
  file_index: number | null;
  raw_sha256: string;
  available: boolean;
  reason: "source_missing" | "source_changed" | null;
  registered_lecture_id: string | null;
};

export type LecturePage = Page<LectureView> & {
  available_sources: LectureSource[];
  sources_next_cursor: string | null;
};

export type LectureDetail = {
  lecture: LectureView;
  raw: {
    revision: string;
    sha256: string;
    char_count: number;
    user_edited: boolean;
    available: boolean;
    time_accuracy: "chunk" | null;
    time_chunks: {
      start_char: number;
      end_char: number;
      start_ms: number;
      end_ms: number;
      accuracy: "chunk";
    }[];
    source_file_name: string;
  };
  clean: {
    clean_revision: string;
    raw_revision: string;
    user_edited: boolean;
    no_teaching_content: boolean;
    text_chars: number;
  } | null;
  source: { available: boolean; reason: string | null; origin: LectureOrigin };
  speaker_verified: false;
  speaker_note: string;
  clean_job: JobView | null;
  import_job: JobView | null;
};

export type CleanPreviewBlock = {
  id: string;
  text: string;
  decision: "keep" | "drop" | "review";
  reason:
    | "teaching"
    | "exam_signal"
    | "irrelevant"
    | "noise"
    | "speaker_uncertain"
    | "mixed_content"
    | "context_needed";
  speaker_hint: "teacher" | "other" | "unknown";
  speaker_verified: false;
};

export type CleanPreview = {
  lecture_id: string;
  raw_revision: string;
  clean_revision: string;
  blocks: CleanPreviewBlock[];
  selected_block_ids: string[];
  coverage: Coverage;
  warnings: string[];
};

export type LectureTextPage = {
  lecture_id: string;
  view: "raw" | "clean";
  revision: string | null;
  blocks: {
    id: string;
    text: string;
    char_range: { start: number; end: number; unit: "codepoint" } | null;
  }[];
  next_cursor: string | null;
  time_accuracy: "chunk" | null;
  time_chunks: {
    start_char: number;
    end_char: number;
    start_ms: number;
    end_ms: number;
    accuracy: "chunk";
  }[];
  speaker_verified: false;
};

/** SUB-R3: verifiable source anchors and learning-index DTOs. */
export type SourceAnchor = {
  anchor_id: string;
  subject_id: string;
  material_id: string;
  material_revision: string;
  artifact_sha256: string;
  block_id: string;
  quote: string;
  char_range: { start: number; end: number; unit: "codepoint" } | null;
  page: number | null;
  slide: number | null;
  section: string | null;
  time_range: { start_ms: number; end_ms: number; accuracy: "chunk" } | null;
  parser_position: { field: string; value: number; basis: "zero_based" | "one_based" | "unknown" } | null;
  validity: "current" | "stale" | "source_deleted";
  user_edited: boolean;
  text_revision?: string;
  mapping?: "exact" | "user_edited_unlocated" | "quality_region";
};

export type StudyCoverageMaterial = {
  material_id: string;
  material_revision: string;
  sha256: string;
  filename: string;
  text_revision?: string;
  effective_text_signature?: string;
  text_origin?: string;
  text_user_edited?: boolean;
  state: "complete" | "partial" | "failed" | "unsupported" | "unprocessed";
  windows_total: number;
  windows_successful: number;
  windows_attempted?: number;
  windows_failed?: number;
  windows_unprocessed?: number;
  windows_expanded?: number;
  leaves_attempted?: number;
  leaves_succeeded?: number;
  leaves_failed?: number;
  leaves_unprocessed?: number;
  failure_code?: string | null;
  quality_reason?: string | null;
  quality_pages?: number[];
  quality_signature?: string;
  blocked_pages?: number[];
  remaining_page_ranges?: [number, number][];
  scope_reason?: string;
  unsupported_reason: string | null;
};

export type StudyExamPendingHint = {
  material_id: string;
  filename: string;
  page: number;
  scope_id: string;
  precision: string;
  row_id?: string | null;
  layout_block_id?: string | null;
  text: string;
  source_sha256: string;
};

export type StudyStatus = {
  exam_pending?: StudyExamPendingHint[];
  subject_id: string;
  revision: string;
  published: boolean;
  source_set: { material_id: string; material_revision: string; sha256: string; text_revision?: string; effective_text_signature?: string }[];
  text_set_digest?: string;
  published_text_set_digest?: string | null;
  study_needs_rebuild?: boolean;
  coverage: {
    scope?: string;
    summary: Coverage;
    materials: StudyCoverageMaterial[];
  } | null;
  coverage_scope?: "published_history" | string;
  current_coverage?: {
    scope: string;
    summary: Coverage;
    materials: StudyCoverageMaterial[];
    excluded: {material_id: string; filename: string; reason: string | null}[];
  };
  historical_coverage?: {
    scope: string;
    summary: Coverage;
    materials: StudyCoverageMaterial[];
    deleted?: number;
    stale?: number;
  };
  counts: {
    concepts: number;
    questions: number;
    relations: number;
    confirmed_relations: number;
    proposed_relations: number;
    rejected_relations: number;
    stale_relations: number;
    exam_signals: number;
    pending_review: number;
  };
  latest_job: JobView | null;
  preparation?: {
    parent_job_id: string;
    phase: string;
    prepared: boolean;
    child_job_id: string | null;
    budget: {
      max_materials: number;
      prepare_timeout_seconds: number;
      max_ocr_tokens_per_image: number;
      max_ocr_output_budget?: number;
    };
    rows: {
      material_id: string;
      filename: string;
      state: string;
      reason: string | null;
      quality: string;
      blocks: number;
      derived: boolean;
    }[];
  } | null;
  preparation_limits?: {max_materials: number; max_ocr_tokens_per_image: number; max_ocr_output_budget: number};
  question_links_revision: string;
  build_estimate: {
    material_count: number;
    window_count: number;
    max_tokens_per_window: number;
    output_budget: number;
    max_windows: number | null;
    max_total_output_budget: number | null;
    plan_batch_windows?: number;
  } | null;
};

export type StudyConcept = {
  concept_id: string;
  name: string;
  path: string;
  aliases: string[];
  source_refs: SourceAnchor[];
  question_count: number;
  confirmed_question_count: number;
  exam_signal_count: number;
  wrong_count: number;
  mastery: number | null;
  assessment_status: "assessed" | "unassessed" | string;
};

export type StudyQuestion = {
  question_id: string;
  subject_id: string;
  material_id: string;
  material_revision: string;
  text_revision?: string | null;
  text: string;
  number: string | null;
  question_type: string | null;
  concept_ids: string[];
  source_refs: SourceAnchor[];
  extraction_status: "complete" | "incomplete";
  source_answer: string | null;
  source_analysis: string | null;
};

export type StudyRelation = {
  relation_id: string;
  subject_id: string;
  from: { kind: string; id: string };
  to: { kind: string; id: string };
  predicate: "explains" | "exercises" | "similar_to" | "same_question" | "exam_signal" | "wrong_attempt_of";
  source_refs: SourceAnchor[];
  review_state: "proposed" | "confirmed" | "rejected";
  validity: "current" | "stale" | "source_deleted";
  created_by: "model" | "user" | "legacy";
  source_revision: string;
};

export type StudySignal = {
  signal_kind?: string;
  signal_id: string;
  subject_id: string;
  claim: "required" | "emphasized" | "excluded" | "uncertain";
  quote: string;
  term: string | null;
  exam_year: number | null;
  speaker_verified: boolean;
  source_refs: SourceAnchor[];
  review_state: "proposed" | "confirmed" | "rejected";
  validity: "current" | "stale" | "source_deleted";
  exam_point_id: string | null;
  source_status: "located" | "legacy_unlocated";
};

export type StudyConceptDetail = {
  concept: StudyConcept & { mastery?: number | null; assessment_status?: string };
  revision: string;
  questions: { confirmed: StudyQuestion[]; proposed: StudyQuestion[] };
  exam_signals: StudySignal[];
  wrong_entries: {
    entry_id: string;
    question: string;
    status: string;
    mastery: number | null;
    attempt_count: number;
  }[];
  relations: StudyRelation[];
  source_links: SourceResolution[];
};

export type StudyQuestionDetail = {
  exam_pending?: StudyExamPendingHint[];
  question: StudyQuestion;
  revision: string;
  question_links_revision: string;
  source_material: {
    material_id: string;
    kind: string | null;
    exam_year: number | null;
    term: string | null;
    filename: string | null;
    source_quality: "complete" | "needs_review" | string | null;
    derived_source: boolean;
  };
  concepts: { concept_id: string; name: string; confirmed: boolean }[];
  related_questions: StudyRelation[];
  exam_signals: StudySignal[];
  wrong_entries: {
    entry_id: string;
    question: string;
    status: string;
    attempt_count: number;
    validity: string;
  }[];
  source_links: SourceResolution[];
};

export type SourceResolution = {
  anchor: SourceAnchor;
  status: "current" | "stale" | "source_deleted";
  block_text: string | null;
  url: string | null;
  lesson_sources?: (import("@/lib/subject-lessons").LessonEvidence & {
    lesson_title_at_extraction: string; snapshot_available: boolean; audio_available: boolean;
    current: boolean; url: string;
  })[];
};

export type WrongQuestionLink = {
  wrong_entry_id: string;
  subject_id: string;
  question_id: string | null;
  concept_ids: string[];
  source_refs: SourceAnchor[];
  review_state: "proposed" | "confirmed" | "rejected";
  validity: "current" | "stale" | "source_deleted";
};

export type WrongLinkView = {
  entry_id: string;
  question: StudyQuestion | null;
  link: WrongQuestionLink | null;
  revision: string;
  attempts: number;
  status: string;
};

export type SourceRef = {
  material_id: string;
  material_revision: string;
  source_sha256: string;
  text_revision: string;
  block_id: string;
  locator:
    | {kind: "page"; page: number}
    | {kind: "slide"; slide: number}
    | {kind: "text_range"; start: number; end: number}
    | {kind: "time_range"; start_ms: number; end_ms: number}
    | {kind: "image_region"; image_id: string; x: number; y: number; width: number; height: number}
    | {kind: "unlocated"};
  quote: string | null;
  content_hash: string;
  asset_hash?: string;
};

export type CanonicalAlias = {
  language: string;
  literal: string;
  origin: "source_explicit" | "user_asserted" | "ai_inferred";
  evidence: SourceRef[];
  review_state: "proposed" | "confirmed" | "rejected";
};

export type CanonicalConcept = {
  id: string;
  display_name: string;
  kind: string;
  aliases: CanonicalAlias[];
  course_node_ids: string[];
  descriptions: ContentPart[];
  evidence: SourceRef[];
  revision: string;
  redirects: string[];
  canonical_id: string;
  status: "active" | "merged" | "split";
  merged_into: string | null;
  split_into: string[];
  legacy_ids: string[];
  source_mentions: {
    mention_id: string;
    literal: string;
    language: string;
    origin: string;
    review_state: string;
    source_refs: SourceRef[];
    validity: "current" | "stale" | "source_deleted";
  }[];
  evidence_validity: {block_id?: string; validity: string}[];
  validity: "current" | "stale" | "source_deleted";
};

export type ContentPart = {
  id: string;
  kind: "text" | "math" | "code" | "table" | "image" | "caption" | "unknown";
  text: string;
  source_refs: SourceRef[];
  completeness: "complete" | "partial" | "incomplete" | "unknown";
  asset_ref?: string;
};

export type Subquestion = {
  id: string;
  label: string;
  statement_parts: ContentPart[];
};

export type CanonicalQuestion = {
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
  validity: "current" | "stale" | "source_deleted";
  source_units: {material_id: string; block_id: string; order: number; page: number | null; slide: number | null; text_revision: string}[];
  legacy_ids: string[];
};

export type CanonicalSignal = {
  signal_id: string;
  claim: "required" | "emphasized" | "excluded" | "uncertain";
  quote: string;
  term: string | null;
  exam_year: number | null;
  source_refs: SourceRef[];
  review_state: "proposed" | "confirmed" | "rejected";
  validity: "current" | "stale" | "source_deleted";
  origin: "source_explicit" | "user_asserted" | "ai_inferred";
  risk: boolean;
};

export type CanonicalRelation = {
  id: string;
  predicate: "explains" | "exercises" | "similar_to" | "same_question" | "exam_signal" | "wrong_attempt_of" | "requires" | "applies_under";
  from: {kind: string; id: string};
  to: {kind: string; id: string};
  source_refs: SourceRef[];
  origin: "source_explicit" | "user_asserted" | "ai_inferred";
  review_state: "proposed" | "confirmed" | "rejected";
  validity: "current" | "stale" | "source_deleted";
  revision: string;
  exam_signal?: {claim: string; quote: string; term: string | null; exam_year: number | null};
  risk: boolean;
  high_risk: boolean;
};

export type ReviewItem = {
  kind: "relation" | "concept_proposal";
  id: string;
  revision: string;
  predicate?: string;
  from?: {kind: string; id: string};
  to?: {kind: string; id: string};
  from_concept_id?: string;
  to_concept_id?: string;
  literals?: string[];
  review_state: string;
  validity?: string;
  risk: boolean;
  high_risk: boolean;
  source_refs: SourceRef[];
  summary: string;
};

export type ReviewBatch = {
  batch_id: string;
  kind: "relation" | "concept";
  status: "preview" | "confirmed" | "rejected" | "undone";
  snapshot_revision: string;
  created_at: string;
  items: ReviewItem[];
  high_risk_ids: string[];
  blocked_ids: string[];
  default_selected_ids: string[];
  selected_ids: string[];
  review_state: "confirmed" | "rejected" | null;
  operation_id: string | null;
  confirmed_at: string | null;
  undone_at: string | null;
};

export type CanonicalQuestionView = {
  kind: "question";
  requested_id: string;
  status: "resolved" | "stale" | "source_deleted" | "legacy_unmapped" | "not_found" | "ambiguous";
  canonical_id: string | null;
  reason: string;
  question?: CanonicalQuestion;
  material_name?: string | null;
  concepts?: {concept_id: string; display_name: string}[];
  source_links?: {
    anchor?: SourceAnchor;
    status?: string;
    url?: string | null;
    block_text?: string | null;
    material_id: string;
    block_id: string;
    page?: number | null;
    slide?: number | null;
    quote?: string | null;
    validity?: string;
    reason?: string;
  }[];
  choices?: {concept_id?: string; display_name?: string}[];
};

export type Page<T> = { items: T[]; next_cursor: string | null; revision: string; meta_revision?: string };

export type ParsedBlock = {
  id: string;
  text: string;
  page: number | null;
  slide: number | null;
  section: string | null;
  char_range: { start: number; end: number; unit: "codepoint" } | null;
  formula_status?: "needs_review" | string | null;
  derived_from?: {
    kind: string;
    strategy?: string;
    source_sha256?: string;
    source_file?: string;
    region?: { x: number; y: number; width: number; height: number };
    exact_pixels?: boolean;
  } | null;
};

export type ParsedPageQuality = {
  page: number;
  page_idx: number;
  chars: number;
  replacement_count: number;
  replacement_ratio: number;
  empty?: boolean;
  has_visual_content?: boolean | null;
  has_image_content?: boolean | null;
  has_substantial_vector?: boolean | null;
  has_visible_content?: boolean | null;
  has_source_text?: boolean | null;
  has_source_visual?: boolean | null;
  content_kind?: "text" | "image" | "vector" | "mixed" | "empty" | "decorative" | "unknown" | string;
  private_use_count?: number | null;
  quality_version?: string | null;
  evaluated_quality_version?: string;
  reasons?: string[];
  processing?: string;
  risk?: string;
  review_state?: string;
  fact_eligible?: boolean;
  status: "complete" | "warning" | "needs_review" | "unreadable" | "empty" | string;
  reason: string;
  parser_signature?: string;
  strategy?: string;
  derived?: boolean;
};

export type ParsedView = {
  status: "available" | "unavailable" | "stale";
  parser_signature: string | null;
  artifact_sha256: string;
  quality?: "complete" | "needs_review" | "warning" | string;
  quality_reason?: string;
  quality_pages?: ParsedPageQuality[];
  quality_summary?: {page_count: number; needs_review_pages: number[]; warning_pages: number[]; empty_pages: number[]};
  quality_signature?: string;
  quality_basis?: string;
  page_ocr_pages?: number[];
  legacy_parser?: boolean;
  derived?: boolean;
  blocks: ParsedBlock[];
  next_cursor: string | null;
  total_blocks?: number;
};

export type ChunkView = {
  status: "available" | "unavailable";
  items: {
    chunk_id: string;
    text: string;
    file_name: string | null;
    page: number | null;
    position: number | null;
    text_revision?: string;
    effective_text_signature?: string;
    block_id?: string | null;
    mapping?: string | null;
  }[];
  next_cursor: string | null;
  total: number;
  text_revision?: string;
  effective_text_signature?: string;
  text_set_digest?: string | null;
};

export type RepairDifference = {
  kind: "original_missing" | "raw_missing" | "raw_differs" | "both_missing";
  material_id: string;
  filename: string;
  material_kind: string;
  can_repair: boolean;
  message: string;
};

export type RepairPreview = {
  preview_id: string;
  preview_revision: string;
  catalog_revision: string;
  legacy_projection: boolean;
  differences: RepairDifference[];
  can_repair: boolean;
};

const AUDIO_RE = /\.(mp3|m4a|wav|flac|ogg|oga|opus|aac|amr|wma)$/i;
const KIND_BY_EXTENSION: Record<string, MaterialKind> = {
  pdf: "textbook",
  epub: "textbook",
  ppt: "ppt",
  pptx: "ppt",
  docx: "assignment",
  doc: "assignment",
  md: "assignment",
  txt: "assignment",
  png: "board",
  jpg: "board",
  jpeg: "board",
  webp: "board",
};

export function suggestedKind(filename: string): MaterialKind {
  const match = /\.([a-z0-9]+)$/i.exec(filename);
  return (match && KIND_BY_EXTENSION[match[1].toLowerCase()]) || "other";
}

export function isAudioFile(filename: string): boolean {
  return AUDIO_RE.test(filename);
}

export function uuid4(): string {
  const cryptoObj = globalThis.crypto;
  if (cryptoObj && typeof cryptoObj.randomUUID === "function") return cryptoObj.randomUUID();
  // Test/older-browser fallback. The server still validates the UUID4 shape.
  const bytes = new Uint8Array(16);
  for (let index = 0; index < 16; index += 1) bytes[index] = Math.floor(Math.random() * 256);
  bytes[6] = (bytes[6] & 0x0f) | 0x40;
  bytes[8] = (bytes[8] & 0x3f) | 0x80;
  const hex = Array.from(bytes, (value) => value.toString(16).padStart(2, "0")).join("");
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

export type FileClassification = { file: File; kind: MaterialKind };

export type PlannedBatch = {
  kind: MaterialKind;
  files: File[];
};

/** Split user-confirmed categories into visible single-kind sub-batches. */
export function planBatches(classifications: FileClassification[]): PlannedBatch[] {
  const order: MaterialKind[] = [];
  const grouped = new Map<MaterialKind, File[]>();
  for (const item of classifications) {
    if (!grouped.has(item.kind)) {
      order.push(item.kind);
      grouped.set(item.kind, []);
    }
    grouped.get(item.kind)!.push(item.file);
  }
  return order.map((kind) => ({ kind, files: grouped.get(kind)! }));
}

export function fileNameKey(filename: string): string {
  // The server's logical identity is NFC-normalized but case-sensitive (the
  // subject directories live on a case-sensitive filesystem).  The dialog must
  // not invent a conflict for "A.pdf" vs "a.pdf".
  const normalized = filename.normalize("NFC");
  const dot = normalized.lastIndexOf(".");
  if (dot <= 0) return normalized;
  return normalized.slice(0, dot) + normalized.slice(dot).toLowerCase();
}

export function findConflicts(
  classifications: FileClassification[],
  materials: MaterialView[],
): { file: File; kind: MaterialKind; existing: MaterialView }[] {
  const out: { file: File; kind: MaterialKind; existing: MaterialView }[] = [];
  for (const item of classifications) {
    const existing = materials.find(
      (material) =>
        !material.deleted &&
        material.kind === item.kind &&
        fileNameKey(material.filename) === fileNameKey(item.file.name),
    );
    if (existing) out.push({ ...item, existing });
  }
  return out;
}

export function defaultSelectedBlockIds(blocks: CleanPreviewBlock[]): string[] {
  return blocks.filter(block => block.decision === "keep").map(block => block.id);
}

export function toggleSelectedBlock(blocks: CleanPreviewBlock[], selected: string[], blockId: string): string[] {
  if (!blocks.some(block => block.id === blockId)) return selected;
  const next = new Set(selected);
  if (next.has(blockId)) next.delete(blockId);
  else next.add(blockId);
  return blocks.filter(block => next.has(block.id)).map(block => block.id);
}

export function cleanPreviewCounts(blocks: CleanPreviewBlock[]): Record<"keep" | "drop" | "review", number> {
  return blocks.reduce(
    (counts, block) => ({...counts, [block.decision]: counts[block.decision] + 1}),
    {keep: 0, drop: 0, review: 0},
  );
}

/** Materials that already have textual/parsed content to analyse. */
export function eligibleStudyMaterials(materials: MaterialView[]): MaterialView[] {
  return materials.filter(material =>
    !material.deleted &&
    material.representation !== "recording" &&
    material.representation !== "raw_transcript",
  );
}


/** SUB-FIX1-B: every stable index error category maps to one concrete action. */
export const INDEX_ERROR_ACTIONS: Record<string, { key: string; href?: string }> = {
  workbench_embedding_config: { key: "subjectWorkbench.indexActionEmbeddingConfig", href: "/settings/embedding" },
  workbench_embedding_auth: { key: "subjectWorkbench.indexActionEmbeddingAuth", href: "/settings/embedding" },
  workbench_rate_limited: { key: "subjectWorkbench.indexActionRetryLater" },
  workbench_request_timeout: { key: "subjectWorkbench.indexActionRetryLater" },
  workbench_parser_unavailable: { key: "subjectWorkbench.indexActionParser", href: "/settings/document-parsing" },
  workbench_parse_failed: { key: "subjectWorkbench.indexActionParser", href: "/settings/document-parsing" },
  workbench_source_missing: { key: "subjectWorkbench.indexActionPrepareSource" },
  workbench_source_unavailable: { key: "subjectWorkbench.indexActionReselectSource" },
  workbench_source_changed: { key: "subjectWorkbench.indexActionReselectSource" },
  workbench_artifact_invalid: { key: "subjectWorkbench.indexActionRetryIndex" },
  workbench_storage_error: { key: "subjectWorkbench.indexActionRetryLater" },
  workbench_provider_unavailable: { key: "subjectWorkbench.indexActionRetryLater" },
  workbench_vision_unavailable: { key: "subjectWorkbench.indexActionVision", href: "/settings/vision" },
  workbench_invalid_input: { key: "subjectWorkbench.indexActionReselectSource" },
  workbench_provider_auth: { key: "subjectWorkbench.indexActionModelAuth", href: "/settings/models" },
  workbench_budget_exhausted: { key: "subjectWorkbench.indexActionReselectSource" },
  workbench_quality_review_required: { key: "subjectWorkbench.indexActionQualityReview" },
  workbench_internal_error: { key: "subjectWorkbench.indexActionRetryLater" },
};

export function indexErrorAction(code: string | null | undefined): { key: string; href?: string } | null {
  if (!code) return null;
  return INDEX_ERROR_ACTIONS[code] ?? null;
}

export type IndexBuildView = {
  build_id: string; job: JobView; duplicate?: boolean; manifest: Record<string, unknown>[];
  children: Record<string, JobView>; omissions: Record<string, unknown>[]; errors: Record<string, string>;
  coverage: Record<string, {total: number; complete: number; partial: number; awaiting_review: number;
    failed: number; not_started: number; excluded: number; unsupported: number;
    materials: {material_id: string; filename: string; state: string; physical_total: number; eligible_pages: number;
      indexed_pages: number; indexed_blocks: number; reason?: string}[]}>;
  budget: Record<string, {budget?: Budget; wire_calls: number; actual_input_tokens: number | null; actual_output_tokens: number | null}>;
};

export type LectureIndexMode = "highlights" | "selected_blocks" | "full_clean";
export type IndexBuildChoice = {id: string; title: string; material_ids: string[]; build_material_id: string | null; ready: boolean; reason: string | null;
  kind?: string; lesson_id?: string; coverage?: Record<string, unknown>; publication_status?: string;
  requires_partial_ack?: boolean; warning?: string | null;
  effective_material_id?: string | null; fused?: boolean; fusion_publication_id?: string | null;
  fusion_text_revision?: string | null; index_notice?: string;
};
export type LectureEmphasisView = {
  restart_required?: boolean;
  source_display?: {lecture_title: string; recording_name: string | null} | null;
  job: JobView; current: boolean; lecture_id: string; raw_revision: string; clean_revision: string;
  successful_windows: number; total_windows: number; reused_windows: number;
  budget: {budget: Budget; wire_calls: number; actual_input_tokens: number | null; actual_output_tokens: number | null};
  stop_reason: {code: string; message: string} | null;
  points: {candidate_id: string; topic: string; content: string; signal_kind: string; evidence: {block_id: string; quote: string; time_range: {start_ms: number; end_ms: number} | null}[]}[];
};

export type PageOrderPreview = {
  preview_id: string; pdf_pages: number; slides: number; locked: number;
  one_to_one: number; unmatched: number; affected_selections: number; changed_old_groups: number;
  hidden: number[]; different_revision: boolean; saved?: boolean;
};

export class SubjectWorkbenchClient {
  constructor(
    private readonly request: SubjectRequest,
    readonly subjectId: string,
  ) {}

  private teachingFigurePath(mid: string) {
    return this.base("/materials/" + encodeURIComponent(mid) + "/teaching-figures");
  }

  async teachingFigures(mid: string, signal?: AbortSignal) {
    return this.json<import("@/components/subjects/materials/TeachingFigureReview").FigureWorkspace>(
      await this.request(this.teachingFigurePath(mid), {signal}));
  }

  async teachingFigureAction(mid: string, action: "start" | "pause" | "decisions", body: Record<string, unknown>) {
    return this.json(await this.request(this.teachingFigurePath(mid) + "/" + action, {
      method: "POST", headers: {"Content-Type":"application/json"}, body: JSON.stringify(body),
    }));
  }

  async teachingFigureImage(mid: string, fid: string, view: "detail" | "context", signal?: AbortSignal) {
    const response = await this.request(this.teachingFigurePath(mid) + "/" + encodeURIComponent(fid) + "/image?view=" + view, {signal});
    if (!response.ok) await this.json(response);
    return response.blob();
  }

  async coursewareUpgrade(signal?:AbortSignal){
    return this.json<import("@/components/subjects/materials/CoursewareUpgrade").UpgradeInfo>(await this.request(this.base("/courseware-upgrade"),{signal}));
  }
  async updateCoursewareFocusScope(body: {
    digest: string; material_subject_id: string; material_id: string; page: number;
    image_sha256: string; question: string; question_id: string; participants: string[]; common_reference?: string | null;
  }) {
    return this.json<import("@/components/subjects/materials/CoursewareUpgrade").UpgradeInfo>(
      await this.request(this.base("/courseware-upgrade/focus-scope"), {
        method: "POST", headers: {"Content-Type":"application/json"}, body: JSON.stringify(body),
      }),
    );
  }

  async scanCourseware(){return this.json(await this.request(this.base("/courseware-upgrade/scan"),{method:"POST"}));}
  async orderCourseware(body:Record<string,unknown>){return this.json(await this.request(this.base("/courseware-upgrade"),{
    method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)}));}

  private coursewarePath(mid:string) { return this.base("/materials/"+encodeURIComponent(mid)+"/courseware-draft"); }

  async coursewareDraft(mid:string, signal?:AbortSignal) {
    return this.json<import("@/components/subjects/materials/CoursewareDraftReview").CoursewareDraft>(await this.request(this.coursewarePath(mid),{signal}));
  }

  async coursewareSummary(mid:string, offset:number, pending:boolean, signal?:AbortSignal) {
    return this.json<import("./courseware-preview").Summary>(await this.request(this.coursewarePath(mid)+"/summary?"+new URLSearchParams({include_window:"true",offset:String(offset),pending_only:String(pending)}),{signal}));
  }

  async coursewareReceipt(mid:string,page:number,revision:string,signal?:AbortSignal){
    return this.json<{status:string;raw?:string;raw_sha256?:string}>(await this.request(
      this.coursewarePath(mid)+"/pages/"+page+"/receipt?revision="+encodeURIComponent(revision),{signal}));
  }

  async coursewareFocusReceipt(mid: string, page: number, revision: string, key: string, signal?: AbortSignal) {
    const query = new URLSearchParams({revision, focus_key: key});
    return this.json<{status: string; raw?: string}>(await this.request(
      this.coursewarePath(mid) + "/pages/" + page + "/receipt?" + query, {signal}));
  }

  async previousCoursewareManual(mid:string,revision:string,signal?:AbortSignal){
    return this.json<{text:string;revision:string}>(await this.request(this.coursewarePath(mid)+"/previous-manual?revision="+encodeURIComponent(revision),{signal}));
  }

  async coursewareWindow(mid:string, revision:string, offset:number, pending:boolean, signal?:AbortSignal) {
    const query = new URLSearchParams({revision, offset:String(offset), pending_only:String(pending)});
    return this.json<{revision:string;pages:import("./courseware-preview").Reading[]}>(
      await this.request(this.coursewarePath(mid)+"/window?"+query,{signal}));
  }

  async coursewarePageDetails(mid:string, page:number, revision:string, signal?:AbortSignal) {
    return this.json<import("./courseware-preview").PageDetails>(
      await this.request(this.coursewarePath(mid)+"/pages/"+page+"/details?revision="+encodeURIComponent(revision),{signal}));
  }

  async editCoursewareSummary(mid:string,page:number,body:Record<string,unknown>) {
    return this.json<import("./courseware-preview").Summary>(await this.request(this.coursewarePath(mid)+"/pages/"+page+"?compact=true",{
      method:"PATCH",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)}));
  }

  async coursewarePlannedCrop(sid:string, mid:string, digest:string, page:number, image:string, signal?:AbortSignal) {
    const client=new SubjectWorkbenchClient(this.request,sid);
    const params=new URLSearchParams({digest,material_id:mid,page:String(page),image_sha256:image});
    const res=await this.request(client.base("/courseware-upgrade/planned-image?")+params,{signal});
    if(!res.ok)await this.json(res);
    return res.blob();
  }
  async removeCoursewareComparison(mid:string,revision:string) {
    return this.json(await this.request(this.coursewarePath(mid)+"/comparison-reference?"+
      new URLSearchParams({expected_revision:revision}),{method:"DELETE"}));
  }
  async attachCoursewareReference(mid:string,file:File,revision:string,comparisonOnly=false){
    const form=new FormData();form.set("file",file);form.set("expected_revision",revision);form.set("confirmed_order","true");
    return this.json(await this.request(this.coursewarePath(mid)+(comparisonOnly?"/comparison-reference":"/layout-reference"),{method:"POST",body:form}));
  }

  async coursewarePageImage(mid:string,n:number,signal?:AbortSignal,revision?:string) {
    const response=await this.request(this.coursewarePath(mid)+"/pages/"+n+"/image"+(revision?"?revision="+encodeURIComponent(revision):""),{signal});
    if(!response.ok)await this.json(response);
    return response.blob();
  }

  async coursewareAnimation(mid:string,page:number,id:string,revision:string,signal?:AbortSignal) {
    const response=await this.request(this.coursewarePath(mid)+"/pages/"+page+"/animations/"+encodeURIComponent(id)+
      "?revision="+encodeURIComponent(revision),{signal});
    if(!response.ok)await this.json(response);
    return response.blob();
  }

  async editCourseware(mid:string,n:number,body:Record<string,unknown>) {
    return this.json<import("@/components/subjects/materials/CoursewareDraftReview").CoursewareDraft>(await this.request(this.coursewarePath(mid)+"/pages/"+n,{
      method:"PATCH",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)}));
  }

  async confirmCourseware(mid:string,body:Record<string,unknown>) {
    return this.json<{status:string;text_revision:string}>(await this.request(this.coursewarePath(mid)+"/confirm",{
      method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)}));
  }

  private base(path: string): string {
    return `/api/v1/subjects/${encodeURIComponent(this.subjectId)}${path}`;
  }

  private async json<T>(response: Response): Promise<T> {
    if (!response.ok) {
      const failure = await readSubjectFailure(response);
      throw new SubjectActionError(failure.message, failure.kind, {
        status: failure.status,
        code: failure.code,
        retryable: failure.retryable,
      });
    }
    try {
      return (await response.json()) as T;
    } catch {
      throw new SubjectActionError("服务返回了无法解析的内容，请重试。", "protocol");
    }
  }

  async getSubject(signal?: AbortSignal): Promise<{
    subject: { id: string; name: string; term: string; description: string };
    revision: string;
    meta_revision?: string;
  }> {
    return this.json(await this.request(this.base(""), { signal }));
  }

  async listMaterials(options: {
    kind?: MaterialKind;
    cursor?: string | null;
    limit?: number;
    includeDeleted?: boolean;
    includePublications?: boolean;
    signal?: AbortSignal;
  } = {}): Promise<Page<MaterialView> & {publications?: Record<string, MaterialPublication | null>}> {
    const query = new URLSearchParams();
    if (options.kind) query.set("kind", options.kind);
    if (options.cursor) query.set("cursor", options.cursor);
    if (options.limit) query.set("limit", String(options.limit));
    if (options.includeDeleted) query.set("include_deleted", "true");
    if (options.includePublications) query.set("include_publications", "true");
    const suffix = query.size ? `?${query.toString()}` : "";
    return this.json(await this.request(this.base(`/materials${suffix}`), { signal: options.signal }));
  }

  async searchSubject(input: {
    query: string;
    filters?: Partial<QueryFilters>;
    mode?: QueryMode;
    riskMode?: boolean;
    limit?: number;
    cursor?: string | null;
    signal?: AbortSignal;
  }): Promise<QueryPage> {
    const filters: QueryFilters = {
      course_node_ids: [], material_ids: [], kinds: [], roles: [], years: [], terms: [],
      ...(input.filters ?? {}),
    };
    const body = {
      schema_version: 1,
      query: {
        query: input.query,
        filters,
        mode: input.mode ?? "factual",
        limit: input.limit ?? 10,
        cursor: input.cursor ?? null,
      },
      risk_mode: input.riskMode ?? false,
    };
    const response = await this.request(this.base("/learning/query"), {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify(body),
      signal: input.signal,
    });
    return validateQueryPage(await this.json<unknown>(response));
  }

  async getMaterial(materialId: string, signal?: AbortSignal): Promise<MaterialView> {
    return this.json(await this.request(this.base(`/materials/${encodeURIComponent(materialId)}`), { signal }));
  }

  async getMaterialPublication(
    materialId: string,
    signal?: AbortSignal,
  ): Promise<{ material_id: string; publication: MaterialPublication | null }> {
    return this.json(
      await this.request(
        this.base(`/materials/${encodeURIComponent(materialId)}/publication`),
        { signal },
      ),
    );
  }

  async getMaterialPipeline(
    materialId: string,
    signal?: AbortSignal,
  ): Promise<{ material_id: string; pipeline: PipelineRunView | null }> {
    return this.json(
      await this.request(
        this.base(`/materials/${encodeURIComponent(materialId)}/pipeline`),
        { signal },
      ),
    );
  }

  async getPipelineRun(runId: string, signal?: AbortSignal): Promise<{ pipeline: PipelineRunView }> {
    return this.json(
      await this.request(
        this.base(`/learning/pipelines/${encodeURIComponent(runId)}`),
        { signal },
      ),
    );
  }

  async listAllMaterials(signal?: AbortSignal): Promise<Page<MaterialView>> {
    const rows: MaterialView[] = [];
    let cursor: string | null = null;
    const seen = new Set<string>();
    for (let pageIndex = 0; pageIndex < 100; pageIndex++) {
      const page = await this.listMaterials({cursor, limit: 100, signal});
      rows.push(...page.items);
      if (!page.next_cursor) return {...page, items: rows};
      if (seen.has(page.next_cursor)) break;
      seen.add(page.next_cursor);
      cursor = page.next_cursor;
    }
    throw new SubjectActionError("材料列表过大或分页无效，请刷新后重试。", "protocol");
  }

  async listLectures(options: {
    cursor?: string | null;
    sourcesCursor?: string | null;
    limit?: number;
    signal?: AbortSignal;
  } = {}): Promise<LecturePage> {
    const query = new URLSearchParams();
    if (options.cursor) query.set("cursor", options.cursor);
    if (options.sourcesCursor) query.set("sources_cursor", options.sourcesCursor);
    if (options.limit) query.set("limit", String(options.limit));
    const suffix = query.size ? `?${query.toString()}` : "";
    return this.json(await this.request(this.base(`/lectures${suffix}`), { signal: options.signal }));
  }

  async getLecture(lectureId: string, signal?: AbortSignal): Promise<LectureDetail> {
    return this.json(await this.request(this.base(`/lectures/${encodeURIComponent(lectureId)}`), { signal }));
  }

  async registerLecture(input: {
    origin: LectureOrigin;
    expectedRevision: string;
    asrJobId?: string | null;
    fileIndex?: number | null;
    text?: string;
    title?: string;
    legacySourceId?: string | null;
    requestId?: string;
  }): Promise<LectureView> {
    return this.json(await this.request(this.base("/lectures"), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        request_id: input.requestId ?? uuid4(),
        expected_revision: input.expectedRevision,
        origin: input.origin,
        ...(input.asrJobId ? {asr_job_id: input.asrJobId} : {}),
        ...(input.fileIndex != null ? {file_index: input.fileIndex} : {}),
        ...(input.text != null ? {text: input.text} : {}),
        ...(input.title != null ? {title: input.title} : {}),
        ...(input.legacySourceId ? {legacy_source_id: input.legacySourceId} : {}),
      }),
    }));
  }

  async getLectureText(lectureId: string, input: {
    view: "raw" | "clean";
    revision?: string | null;
    cursor?: string | null;
    limit?: number;
    signal?: AbortSignal;
  }): Promise<LectureTextPage> {
    const query = new URLSearchParams({view: input.view});
    if (input.revision) query.set("revision", input.revision);
    if (input.cursor) query.set("cursor", input.cursor);
    if (input.limit) query.set("limit", String(input.limit));
    return this.json(await this.request(
      this.base(`/lectures/${encodeURIComponent(lectureId)}/text?${query}`),
      {signal: input.signal},
    ));
  }

  async saveRawRevision(lectureId: string, input: {
    text: string;
    expectedRevision: string;
    requestId?: string;
  }): Promise<LectureView> {
    return this.json(await this.request(this.base(`/lectures/${encodeURIComponent(lectureId)}/raw-revisions`), {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        request_id: input.requestId ?? uuid4(),
        expected_revision: input.expectedRevision,
        text: input.text,
      }),
    }));
  }

  async createCleanJob(lectureId: string, input: {
    expectedRevision: string;
    rawRevision: string;
    force?: boolean;
    requestId?: string;
    signal?: AbortSignal;
  }): Promise<{job: JobView; duplicate: boolean; clean_revision: string | null; window_count: number}> {
    return this.json(await this.request(this.base(`/lectures/${encodeURIComponent(lectureId)}/clean-jobs`), {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        request_id: input.requestId ?? uuid4(),
        expected_revision: input.expectedRevision,
        raw_revision: input.rawRevision,
        ...(input.force ? {force: true} : {}),
      }),
      signal: input.signal,
    }));
  }

  async getCleanPreview(lectureId: string, cleanRevision?: string | null, signal?: AbortSignal): Promise<CleanPreview> {
    const query = cleanRevision ? `?clean_revision=${encodeURIComponent(cleanRevision)}` : "";
    return this.json(await this.request(this.base(`/lectures/${encodeURIComponent(lectureId)}/clean-preview${query}`), {signal}));
  }

  async saveCleanRevision(lectureId: string, input: {
    expectedRevision: string;
    baseCleanRevision: string;
    selectedBlockIds: string[];
    editedText?: string | null;
    requestId?: string;
  }): Promise<{
    lecture: LectureView;
    clean_revision: string;
    user_edited: boolean;
    warnings: string[];
    text_sha256: string;
    unlocated_blocks: number;
  }> {
    return this.json(await this.request(this.base(`/lectures/${encodeURIComponent(lectureId)}/clean-revisions`), {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        request_id: input.requestId ?? uuid4(),
        expected_revision: input.expectedRevision,
        base_clean_revision: input.baseCleanRevision,
        selected_block_ids: input.selectedBlockIds,
        edited_text: input.editedText ?? null,
      }),
    }));
  }

  async getIndexBuildChoices(): Promise<{items: IndexBuildChoice[]}> {
    return this.json(await this.request(this.base("/index-build-choices")));
  }

  async listDocumentPairs(includeDissolved = false): Promise<{revision: string; items: DocumentPairView[]}> {
    const suffix = includeDissolved ? "?include_dissolved=true" : "";
    return this.json(await this.request(this.base(`/document-pairs${suffix}`)));
  }

  async getDocumentPair(documentId: string, signal?: AbortSignal): Promise<DocumentPairView> {
    return this.json(await this.request(this.base(`/document-pairs/${encodeURIComponent(documentId)}`), {signal}));
  }

  async createDocumentPair(input: {
    pdfMaterialId: string; pptxMaterialId: string; primaryMaterialId: string;
    relationship?: "same_content" | "different_revision"; title?: string | null; note?: string | null;
    expectedRevision: string; requestId?: string;
  }): Promise<DocumentPairView> {
    return this.json(await this.request(this.base("/document-pairs"), {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        request_id: input.requestId ?? uuid4(), expected_revision: input.expectedRevision,
        pdf_material_id: input.pdfMaterialId, pptx_material_id: input.pptxMaterialId,
        primary_material_id: input.primaryMaterialId,
        relationship: input.relationship ?? "same_content",
        ...(input.title !== undefined ? {title: input.title} : {}),
        ...(input.note !== undefined ? {note: input.note} : {}),
      }),
    }));
  }

  async updateDocumentPair(documentId: string, input: {
    expectedRevision: string; expectedDocumentRevision: string; title?: string | null; note?: string | null;
    relationship?: "different_revision"; requestId?: string;
  }): Promise<DocumentPairView> {
    return this.json(await this.request(this.base(`/document-pairs/${encodeURIComponent(documentId)}`), {
      method: "PATCH", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        request_id: input.requestId ?? uuid4(), expected_revision: input.expectedRevision,
        expected_document_revision: input.expectedDocumentRevision,
        ...(input.title !== undefined ? {title: input.title} : {}),
        ...(input.note !== undefined ? {note: input.note} : {}),
        ...(input.relationship ? {relationship: input.relationship} : {}),
      }),
    }));
  }

  async changeDocumentPairPrimary(documentId: string, input: {
    primaryVariantId: string; expectedRevision: string; expectedDocumentRevision: string; requestId?: string;
  }): Promise<DocumentPairView> {
    return this.json(await this.request(this.base(`/document-pairs/${encodeURIComponent(documentId)}/primary`), {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        request_id: input.requestId ?? uuid4(), expected_revision: input.expectedRevision,
        expected_document_revision: input.expectedDocumentRevision, primary_variant_id: input.primaryVariantId,
      }),
    }));
  }

  async dissolveDocumentPair(documentId: string, input: {
    expectedRevision: string; expectedDocumentRevision: string; requestId?: string;
  }): Promise<DocumentPairView> {
    return this.json(await this.request(this.base(`/document-pairs/${encodeURIComponent(documentId)}/dissolve`), {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        request_id: input.requestId ?? uuid4(), expected_revision: input.expectedRevision,
        expected_document_revision: input.expectedDocumentRevision,
      }),
    }));
  }

  async getDocumentPairSources(documentId: string, signal?: AbortSignal): Promise<DocumentPairSourcesView> {
    return this.json(await this.request(this.base(`/document-pairs/${encodeURIComponent(documentId)}/sources`), {signal}));
  }

  async getDocumentPairAlignment(documentId: string, signal?: AbortSignal): Promise<DocumentPairAlignmentView> {
    return this.json(await this.request(this.base(`/document-pairs/${encodeURIComponent(documentId)}/alignment`), {signal}));
  }

  async pairByPageOrder(documentId: string, input: {
    expectedRevision: string; expectedDocumentRevision: string; replaceConfirmed: boolean; previewId?: string;
  }): Promise<PageOrderPreview> {
    return this.json(await this.request(this.base(`/document-pairs/${encodeURIComponent(documentId)}/alignment/page-order`), {
      method: "POST", headers: {"Content-Type":"application/json"},
      body: JSON.stringify({expected_revision: input.expectedRevision, expected_document_revision: input.expectedDocumentRevision,
        replace_confirmed: input.replaceConfirmed, ...(input.previewId ? {preview_id: input.previewId, request_id: uuid4()} : {})}),
    }));
  }

  async planDocumentPairAlignment(documentId: string, input: {
    expectedRevision: string; expectedDocumentRevision: string; expectedAlignmentRevision?: string | null;
    requestId?: string;
  }): Promise<DocumentPairPlanResult> {
    return this.json(await this.request(this.base(`/document-pairs/${encodeURIComponent(documentId)}/alignment/plan`), {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        request_id: input.requestId ?? uuid4(), expected_revision: input.expectedRevision,
        expected_document_revision: input.expectedDocumentRevision,
        expected_alignment_revision: input.expectedAlignmentRevision ?? null,
      }),
    }));
  }

  async saveDocumentPairAlignment(documentId: string, input: {
    expectedRevision: string; expectedDocumentRevision: string; expectedAlignmentRevision: string;
    sourceSetDigest: string; units: DocumentPairAlignmentUnit[]; confirm: boolean; requestId?: string;
  }): Promise<DocumentPairSaveResult> {
    const units = input.units.map(unit => ({
      logical_unit_id: unit.logical_unit_id, relation: unit.relation, status: unit.status,
      region_links: unit.region_links ?? [],
      sources: unit.sources.map(source => ({variant_id: source.variant_id, unit_id: source.unit_id, bbox: source.bbox})),
    }));
    return this.json(await this.request(this.base(`/document-pairs/${encodeURIComponent(documentId)}/alignment`), {
      method: "PUT", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        request_id: input.requestId ?? uuid4(), expected_revision: input.expectedRevision,
        expected_document_revision: input.expectedDocumentRevision,
        expected_alignment_revision: input.expectedAlignmentRevision,
        source_set_digest: input.sourceSetDigest, units, confirm: input.confirm,
      }),
    }));
  }

  async getMaterialFusionProvenance(materialId: string, signal?: AbortSignal): Promise<DocumentFusionProvenance | null> {
    try {
      return await this.json(await this.request(this.base(`/materials/${encodeURIComponent(materialId)}/fusion-provenance`), {signal}));
    } catch {
      return null;
    }
  }

  async getPairPixels(documentId: string, materialId: string, page: number, signal?: AbortSignal) {
    const response = await this.request(this.base(`/document-pairs/${encodeURIComponent(documentId)}/source-pixels/${encodeURIComponent(materialId)}/${page}`), {signal});
    return {blob: await response.blob(), scope: response.headers.get("X-Pixel-Scope")};
  }

  async reconcileDocumentFusionReadings(documentId: string, signal?: AbortSignal): Promise<DocumentFusionView> {
    return this.json(await this.request(this.base(`/document-pairs/${encodeURIComponent(documentId)}/fusion/readings`), {method: "POST", signal}));
  }

  async getDocumentFusion(documentId: string, signal?: AbortSignal): Promise<DocumentFusionView> {
    return this.json(await this.request(this.base(`/document-pairs/${encodeURIComponent(documentId)}/fusion`), {signal}));
  }

  async buildDocumentFusion(documentId: string, input: {
    expectedRevision: string; expectedDocumentRevision: string; expectedAlignmentRevision: string;
    requestId?: string; expectedFusionRevision?: string;
  }): Promise<DocumentFusionView & {collection_revision: string}> {
    return this.json(await this.request(this.base(`/document-pairs/${encodeURIComponent(documentId)}/fusion/build`), {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        request_id: input.requestId ?? uuid4(), expected_revision: input.expectedRevision,
        expected_document_revision: input.expectedDocumentRevision,
        expected_alignment_revision: input.expectedAlignmentRevision,
        expected_fusion_revision: input.expectedFusionRevision,
      }),
    }));
  }

  async selectDocumentFusion(documentId: string, input: {
    expectedFusionRevision: string; expectedDocumentRevision: string; expectedAlignmentRevision: string;
    logicalUnitId: string; segmentId: string; candidateId?: string; text?: string; requestId?: string;
    action?: "select" | "edit" | "revoke";
  }): Promise<DocumentFusionView> {
    return this.json(await this.request(this.base(`/document-pairs/${encodeURIComponent(documentId)}/fusion/selection`), {
      method: "PATCH", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        request_id: input.requestId ?? uuid4(),
        expected_fusion_revision: input.expectedFusionRevision,
        expected_document_revision: input.expectedDocumentRevision,
        expected_alignment_revision: input.expectedAlignmentRevision,
        logical_unit_id: input.logicalUnitId, segment_id: input.segmentId,
        candidate_id: input.candidateId ?? null, text: input.text ?? null,
        action: input.action,
      }),
    }));
  }

  async saveFusionSelections(documentId: string, view: DocumentFusionView, requestId: string, changes: FusionChange[]): Promise<FusionBatchResult> {
    return this.json(await this.request(this.base(`/document-pairs/${encodeURIComponent(documentId)}/fusion/selections`), {
      method: "PATCH", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({request_id: requestId, expected_document_revision: view.document_revision,
        expected_alignment_revision: view.alignment_revision, expected_fusion_revision: view.fusion_revision, changes}),
    }));
  }

  async reviewDocumentFusionPlan(documentId: string, input: {
    expectedFusionRevision: string; expectedDocumentRevision: string; expectedAlignmentRevision: string;
    mode: "all_problems" | "selected"; segmentIds?: string[];
    regions?: {source_unit_id: string; bbox: number[]}[];
  }): Promise<DocumentRepairPlan> {
    return this.json(await this.request(this.base(`/document-pairs/${encodeURIComponent(documentId)}/fusion/review-plan`), {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        expected_fusion_revision: input.expectedFusionRevision,
        expected_document_revision: input.expectedDocumentRevision,
        expected_alignment_revision: input.expectedAlignmentRevision,
        mode: input.mode, ...(input.segmentIds ? {segment_ids: input.segmentIds} : {}),
        ...(input.regions ? {regions: input.regions} : {}),
      }),
    }));
  }

  async createDocumentFusionVisualJob(documentId: string, input: {
    expectedFusionRevision: string; expectedDocumentRevision: string; segmentIds: string[];
    budget?: Record<string, unknown>; modelRef?: Record<string, string>; requestId?: string;
  }): Promise<DocumentFusionJob> {
    return this.json(await this.request(this.base(`/document-pairs/${encodeURIComponent(documentId)}/fusion/visual-jobs`), {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        request_id: input.requestId ?? uuid4(), expected_fusion_revision: input.expectedFusionRevision,
        expected_document_revision: input.expectedDocumentRevision, segment_ids: input.segmentIds,
        budget: input.budget, model_ref: input.modelRef,
      }),
    }));
  }

  async getDocumentFusionJob(jobId: string, signal?: AbortSignal): Promise<DocumentFusionJob> {
    return this.json(await this.request(this.base(`/document-fusion-jobs/${encodeURIComponent(jobId)}`), {signal}));
  }

  async getDocumentFusionImage(jobId: string, targetId: string, signal?: AbortSignal): Promise<Blob> {
    const response = await this.request(this.base(`/document-fusion-jobs/${encodeURIComponent(jobId)}/targets/${encodeURIComponent(targetId)}/image`), {signal});
    if (!response.ok) await this.json(response);
    return response.blob();
  }

  async cancelDocumentFusionJob(jobId: string): Promise<DocumentFusionJob> {
    return this.json(await this.request(this.base(`/document-fusion-jobs/${encodeURIComponent(jobId)}/cancel`), {method: "POST"}));
  }



  async importDocumentFusionQualityCandidates(documentId: string, input: {
    expectedFusionRevision: string; expectedDocumentRevision: string; expectedAlignmentRevision: string;
    qualityJobId: string; expectedJobRevision: string; candidateIds: string[]; requestId?: string;
  }): Promise<{document_id: string; imported_candidate_ids: string[]; fusion_revision: string}> {
    return this.json(await this.request(this.base(`/document-pairs/${encodeURIComponent(documentId)}/fusion/quality-candidates`), {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({request_id: input.requestId ?? uuid4(),
        expected_fusion_revision: input.expectedFusionRevision,
        expected_document_revision: input.expectedDocumentRevision,
        expected_alignment_revision: input.expectedAlignmentRevision,
        quality_job_id: input.qualityJobId, expected_job_revision: input.expectedJobRevision,
        candidate_ids: input.candidateIds}),
    }));
  }

  async confirmDocumentFusionQuality(documentId: string, input: {
    expectedFusionRevision: string; expectedDocumentRevision: string; expectedAlignmentRevision: string;
    candidateId: string; textHash: string; assessmentId: string; imageHash: string;
    regionIds: string[]; reason?: string; correction?: {region_id: string; required: boolean; bbox?: number[]}; requestId?: string;
  }): Promise<Record<string, unknown>> {
    return this.json(await this.request(this.base(`/document-pairs/${encodeURIComponent(documentId)}/fusion/quality-confirmations`), {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({request_id: input.requestId ?? uuid4(),
        expected_fusion_revision: input.expectedFusionRevision,
        expected_document_revision: input.expectedDocumentRevision,
        expected_alignment_revision: input.expectedAlignmentRevision,
        candidate_id: input.candidateId, text_hash: input.textHash,
        assessment_id: input.assessmentId, image_hash: input.imageHash,
        region_ids: input.regionIds, reason: input.reason ?? "", ...(input.correction ? {correction: input.correction} : {})}),
    }));
  }

  async getDocumentVisualModels(signal?: AbortSignal): Promise<{available: boolean; models: {profile_id: string; model_id: string; fingerprint: string; model_name: string; availability: {available: boolean; reason?: string}}[]}> {
    return this.json(await this.request(this.base("/document-visual/models"), {signal}));
  }

  async reviewMaterialQualityPlan(materialId: string, input: {
    expectedMaterialRevision: string; expectedParseRevision: string; expectedTextRevision: string;
  }): Promise<DocumentRepairPlan> {
    return this.json(await this.request(this.base(`/materials/${encodeURIComponent(materialId)}/quality/review-plan`), {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({expected_material_revision: input.expectedMaterialRevision,
        expected_parse_revision: input.expectedParseRevision,
        expected_text_revision: input.expectedTextRevision}),
    }));
  }

  async createDocumentQualityJob(input: {
    owner: "material" | "pair"; ownerId: string; planId: string; planRequest: Record<string, unknown>;
    targetIds: string[]; modelRef?: Record<string, string>; budget?: Record<string, unknown>; requestId?: string;
  }): Promise<DocumentQualityJob> {
    return this.json(await this.request(this.base("/document-quality-jobs"), {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({request_id: input.requestId ?? uuid4(), owner: input.owner,
        owner_id: input.ownerId, plan_id: input.planId, plan_request: input.planRequest,
        target_ids: input.targetIds, model_ref: input.modelRef, budget: input.budget}),
    }));
  }

  async getDocumentQualityJob(jobId: string, signal?: AbortSignal): Promise<DocumentQualityJob> {
    return this.json(await this.request(this.base(`/document-quality-jobs/${encodeURIComponent(jobId)}`), {signal}));
  }

  async getDocumentQualityImage(jobId: string, imageId: string, signal?: AbortSignal): Promise<Blob> {
    const response = await this.request(this.base(`/document-quality-jobs/${encodeURIComponent(jobId)}/images/${encodeURIComponent(imageId)}`), {signal});
    if (!response.ok) await this.json(response);
    return response.blob();
  }

  async cancelDocumentQualityJob(jobId: string, expectedRevision: string, requestId?: string): Promise<DocumentQualityJob> {
    return this.json(await this.request(this.base(`/document-quality-jobs/${encodeURIComponent(jobId)}/cancel`), {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({request_id: requestId ?? uuid4(), expected_job_revision: expectedRevision}),
    }));
  }

  async resumeDocumentQualityJob(jobId: string, input: {expectedRevision: string; planId: string; requestId?: string}): Promise<DocumentQualityJob> {
    return this.json(await this.request(this.base(`/document-quality-jobs/${encodeURIComponent(jobId)}/resume`), {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({request_id: input.requestId ?? uuid4(), expected_job_revision: input.expectedRevision,
        expected_plan_id: input.planId}),
    }));
  }

  async getMaterialQuality(materialId: string, signal?: AbortSignal): Promise<MaterialQualityView> {
    return this.json(await this.request(this.base(`/materials/${encodeURIComponent(materialId)}/quality/candidates`), {signal}));
  }

  async importMaterialQualityCandidates(materialId: string, input: {
    expectedMaterialRevision: string; expectedTextRevision: string; qualityJobId: string;
    expectedJobRevision: string; candidateIds: string[]; requestId?: string;
  }): Promise<MaterialQualityView> {
    return this.json(await this.request(this.base(`/materials/${encodeURIComponent(materialId)}/quality/candidates`), {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({request_id: input.requestId ?? uuid4(),
        expected_material_revision: input.expectedMaterialRevision,
        expected_text_revision: input.expectedTextRevision, quality_job_id: input.qualityJobId,
        expected_job_revision: input.expectedJobRevision, candidate_ids: input.candidateIds}),
    }));
  }

  async selectMaterialQualityCandidate(materialId: string, input: {
    expectedMaterialRevision: string; expectedTextRevision: string; candidateId?: string; text?: string;
    action?: "select" | "edit" | "revoke"; requestId?: string; replaceManual?: boolean;
  }): Promise<Record<string, unknown>> {
    return this.json(await this.request(this.base(`/materials/${encodeURIComponent(materialId)}/quality/selection`), {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({request_id: input.requestId ?? uuid4(),
        expected_material_revision: input.expectedMaterialRevision,
        expected_text_revision: input.expectedTextRevision, candidate_id: input.candidateId,
        text: input.text, action: input.action, replace_manual: input.replaceManual}),
    }));
  }

  async confirmMaterialQuality(materialId: string, input: {
    expectedMaterialRevision: string; expectedTextRevision: string; candidateId: string;
    textHash: string; assessmentId: string; imageHash: string; regionIds: string[]; reason?: string; correction?: {region_id: string; required: boolean; bbox?: number[]};
  }): Promise<Record<string, unknown>> {
    return this.json(await this.request(this.base(`/materials/${encodeURIComponent(materialId)}/quality/confirmations`), {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({request_id: uuid4(), expected_material_revision: input.expectedMaterialRevision,
        expected_text_revision: input.expectedTextRevision, candidate_id: input.candidateId,
        text_hash: input.textHash, assessment_id: input.assessmentId, image_hash: input.imageHash,
        region_ids: input.regionIds, reason: input.reason ?? "", ...(input.correction ? {correction: input.correction} : {})}),
    }));
  }


  async publishDocumentFusion(documentId: string, input: {
    expectedFusionRevision: string; expectedDocumentRevision: string; expectedAlignmentRevision: string;
    expectedActivePublicationId?: string | null; acceptPartial?: boolean; confirmReplaceManual?: boolean;
    requestId?: string; expectedManualTextRevision?: string | null;
  }): Promise<{publication: DocumentFusionView["publication"]; fusion_revision: string; document_id: string}> {
    return this.json(await this.request(this.base(`/document-pairs/${encodeURIComponent(documentId)}/fusion/publish`), {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({expected_manual_text_revision: input.expectedManualTextRevision,
        request_id: input.requestId ?? uuid4(), expected_fusion_revision: input.expectedFusionRevision,
        expected_document_revision: input.expectedDocumentRevision,
        expected_alignment_revision: input.expectedAlignmentRevision,
        expected_active_publication_id: input.expectedActivePublicationId ?? null,
        accept_partial: input.acceptPartial === true,
        confirm_replace_manual: input.confirmReplaceManual === true,
      }),
    }));
  }

  async getLectureEmphasis(lectureId: string): Promise<{result: LectureEmphasisView | null}> {
    return this.json(await this.request(this.base(`/lectures/${encodeURIComponent(lectureId)}/emphasis`)));
  }

  async getEmphasisJob(jobId: string): Promise<LectureEmphasisView> {
    return this.json(await this.request(this.base(`/emphasis-jobs/${encodeURIComponent(jobId)}`)));
  }

  async createEmphasisJob(lectureId: string, input: {expectedRevision: string; budget: Record<string, unknown>; requestId?: string}): Promise<LectureEmphasisView> {
    return this.json(await this.request(this.base(`/lectures/${encodeURIComponent(lectureId)}/emphasis-jobs`), {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({request_id: input.requestId ?? uuid4(), expected_revision: input.expectedRevision, budget: input.budget}),
    }));
  }

  async resumeEmphasisJob(jobId: string, budget: Record<string, unknown>): Promise<LectureEmphasisView> {
    return this.json(await this.request(this.base(`/emphasis-jobs/${encodeURIComponent(jobId)}/resume`), {
      method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({request_id: uuid4(), budget}),
    }));
  }

  async importLecture(lectureId: string, input: {
    expectedRevision: string;
    rawRevision: string;
    cleanRevision: string;
    confirmTeachingContent: true;
    studyIndex?: {enabled: boolean; associationMaterialIds: string[]};
    indexMode?: LectureIndexMode;
    indexBlockIds?: string[];
    requestId?: string;
  }): Promise<{
    material: MaterialView;
    import_state: "saved";
    retrieval_job: JobView;
    study_job: JobView | null;
    study_error?: string;
    catalog_revision: string;
    duplicate: boolean;
  }> {
    return this.json(await this.request(this.base(`/lectures/${encodeURIComponent(lectureId)}/imports`), {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        request_id: input.requestId ?? uuid4(),
        expected_revision: input.expectedRevision,
        raw_revision: input.rawRevision,
        clean_revision: input.cleanRevision,
        confirm_teaching_content: true,
        ...(input.indexMode ? {index_mode: input.indexMode, index_block_ids: input.indexBlockIds} : {}),
        ...(input.studyIndex ? {study_index: {
          enabled: input.studyIndex.enabled,
          association_material_ids: input.studyIndex.associationMaterialIds,
        }} : {}),
      }),
    }));
  }

  async getStudyStatus(signal?: AbortSignal): Promise<StudyStatus> {
    return this.json(await this.request(this.base("/study-index/status"), {signal}));
  }

  async getBudgetSettings(signal?: AbortSignal): Promise<BudgetSettings> {
    return this.json(await this.request(this.base("/learning/budget-settings"), {signal}));
  }

  async updateBudgetSettings(input: {
    expectedRevision: string;
    learningIndex?: Partial<BudgetDefault>;
    retrievalIndex?: Partial<BudgetDefault>;
    requestId?: string;
    signal?: AbortSignal;
  }): Promise<{settings: BudgetSettings; duplicate: boolean}> {
    return this.json(await this.request(this.base("/learning/budget-settings"), {
      method: "PUT",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        request_id: input.requestId ?? uuid4(),
        expected_revision: input.expectedRevision,
        ...(input.learningIndex ? {learning_index: input.learningIndex} : {}),
        ...(input.retrievalIndex ? {retrieval_index: input.retrievalIndex} : {}),
      }),
      signal: input.signal,
    }));
  }

  async createStudyJob(input: {
    expectedRevision: string;
    materialIds?: string[];
    requestId?: string;
    allowQualityReview?: boolean;
    budget?: Record<string, unknown>;
    signal?: AbortSignal;
  }): Promise<{job: JobView; duplicate: boolean; estimate: StudyStatus["build_estimate"]}> {
    return this.json(await this.request(this.base("/study-index/jobs"), {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        request_id: input.requestId ?? uuid4(),
        expected_revision: input.expectedRevision,
        material_ids: input.materialIds ?? null,
        mode: "build",
        allow_quality_review: Boolean(input.allowQualityReview),
        ...(input.budget ? {budget: input.budget} : {}),
      }),
      signal: input.signal,
    }));
  }

  async continueProcessing(input: {
    runId?: string;
    runRevision?: string;
    jobId: string;
    jobRevision: string;
    budget: Record<string, unknown>;
    requestId?: string;
    signal?: AbortSignal;
  }): Promise<{job: JobView; duplicate: boolean; continuation: Record<string, unknown>}> {
    return this.json(await this.request(this.base("/learning/pipeline-runs"), {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        action: "continue",
        request_id: input.requestId ?? uuid4(),
        job_id: input.jobId,
        expected_job_revision: input.jobRevision,
        run_id: input.runId,
        expected_run_revision: input.runRevision,
        budget: input.budget,
      }),
      signal: input.signal,
    }));
  }

  async retryUpdate(input: {
    intentId: string;
    expectedRevision: string;
    requestId?: string;
    signal?: AbortSignal;
  }): Promise<{update: UpdateIntentView; duplicate: boolean}> {
    return this.json(await this.request(this.base(`/learning/updates/${encodeURIComponent(input.intentId)}/retry`), {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        request_id: input.requestId ?? uuid4(),
        expected_revision: input.expectedRevision,
      }),
      signal: input.signal,
    }));
  }

  async getUpdateIntent(intentId: string, signal?: AbortSignal): Promise<{update: UpdateIntentView}> {
    return this.json(await this.request(this.base(`/learning/updates/${encodeURIComponent(intentId)}`), {signal}));
  }

  async listCanonicalConcepts(options: {q?: string; signal?: AbortSignal} = {}): Promise<{revision: string; concepts: CanonicalConcept[]; count: number}> {
    const query = new URLSearchParams();
    if (options.q) query.set("q", options.q);
    return this.json(await this.request(this.base(`/learning/concepts${query.size ? `?${query}` : ""}`), {signal: options.signal}));
  }

  async getCanonicalConcept(conceptId: string, signal?: AbortSignal): Promise<{concept: CanonicalConcept; revision: string; resolution: Record<string, unknown>}> {
    return this.json(await this.request(this.base(`/learning/concepts/${encodeURIComponent(conceptId)}`), {signal}));
  }

  async applyConceptCommands(input: {
    expectedRevision: string;
    commands: Array<Record<string, unknown>>;
    requestId?: string;
  }): Promise<{results: Record<string, unknown>[]; concepts: CanonicalConcept[]; revision: string; duplicate?: boolean}> {
    return this.json(await this.request(this.base("/learning/concepts/commands"), {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({request_id: input.requestId ?? uuid4(), expected_revision: input.expectedRevision, commands: input.commands}),
    }));
  }

  async listCanonicalQuestions(options: {q?: string; materialId?: string; conceptId?: string; limit?: number; offset?: number; signal?: AbortSignal} = {}): Promise<{revision: string; questions: CanonicalQuestion[]; items: CanonicalQuestion[]; total: number; next_offset: number | null}> {
    const query = new URLSearchParams();
    if (options.q) query.set("q", options.q);
    if (options.materialId) query.set("material_id", options.materialId);
    if (options.conceptId) query.set("concept_id", options.conceptId);
    if (options.limit) query.set("limit", String(options.limit));
    if (options.offset) query.set("offset", String(options.offset));
    return this.json(await this.request(this.base(`/learning/questions${query.size ? `?${query}` : ""}`), {signal: options.signal}));
  }

  async listAllCanonicalQuestions(options: {signal?: AbortSignal} = {}): Promise<{revision: string; questions: CanonicalQuestion[]}> {
    const questions: CanonicalQuestion[] = [];
    let offset = 0;
    let revision = "";
    for (;;) {
      const page = await this.listCanonicalQuestions({limit: 200, offset, signal: options.signal});
      if (revision && page.revision !== revision) throw new Error("Question list changed while loading; please refresh.");
      revision = page.revision;
      questions.push(...page.questions);
      if (page.next_offset == null) return {revision, questions};
      if (page.next_offset <= offset || page.next_offset > 10000) throw new Error("Question list exceeds the supported pagination limit.");
      offset = page.next_offset;
    }
  }

  async listAllCanonicalRelations(options: {reviewState?: string; predicate?: string; signal?: AbortSignal} = {}): Promise<{revision: string; relations: CanonicalRelation[]; signals: CanonicalSignal[]}> {
    const relations: CanonicalRelation[] = [];
    const signals = new Map<string, CanonicalSignal>();
    let offset = 0;
    let revision = "";
    for (;;) {
      const page = await this.listCanonicalRelations({...options, limit: 200, offset});
      if (revision && page.revision !== revision) throw new Error("Relation list changed while loading; please refresh.");
      revision = page.revision;
      relations.push(...page.relations);
      for (const signal of page.signals) signals.set(signal.signal_id, signal);
      if (page.next_offset == null) return {revision, relations, signals: [...signals.values()]};
      if (page.next_offset <= offset || page.next_offset > 10000) throw new Error("Relation list exceeds the supported pagination limit.");
      offset = page.next_offset;
    }
  }

  async getCanonicalQuestionAsset(questionId: string, assetRef: string, signal?: AbortSignal): Promise<Blob> {
    const response = await this.request(this.base(`/learning/questions/${encodeURIComponent(questionId)}/assets/${encodeURIComponent(assetRef)}`), {signal});
    if (!response.ok) await this.json(response);
    return response.blob();
  }

  async getCanonicalQuestionView(questionId: string, signal?: AbortSignal): Promise<CanonicalQuestionView> {
    return this.json(await this.request(this.base(`/learning/question-view/${encodeURIComponent(questionId)}`), {signal}));
  }

  async listCanonicalRelations(options: {reviewState?: string; predicate?: string; entityKind?: string; entityId?: string; validity?: string; limit?: number; offset?: number; signal?: AbortSignal} = {}): Promise<{revision: string; relations: CanonicalRelation[]; signals: CanonicalSignal[]; total: number; next_offset: number | null}> {
    const query = new URLSearchParams();
    if (options.reviewState) query.set("review_state", options.reviewState);
    if (options.predicate) query.set("predicate", options.predicate);
    if (options.entityKind) query.set("entity_kind", options.entityKind);
    if (options.entityId) query.set("entity_id", options.entityId);
    if (options.validity) query.set("validity", options.validity);
    if (options.limit) query.set("limit", String(options.limit));
    if (options.offset) query.set("offset", String(options.offset));
    return this.json(await this.request(this.base(`/learning/relations${query.size ? `?${query}` : ""}`), {signal: options.signal}));
  }

  async applyRelationCommands(input: {expectedRevision: string; commands: Array<Record<string, unknown>>; requestId?: string}): Promise<{results: Record<string, unknown>[]; relations: CanonicalRelation[]; revision: string; duplicate?: boolean}> {
    return this.json(await this.request(this.base("/learning/relations/commands"), {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({request_id: input.requestId ?? uuid4(), expected_revision: input.expectedRevision, commands: input.commands}),
    }));
  }

  async previewReview(input: {expectedRevision: string; kind?: "relation" | "concept"; entityIds?: string[]; includeHighRisk?: boolean; requestId?: string}): Promise<{batch: ReviewBatch; revision: string; duplicate?: boolean}> {
    return this.json(await this.request(this.base("/learning/review/preview"), {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        request_id: input.requestId ?? uuid4(),
        expected_revision: input.expectedRevision,
        kind: input.kind ?? "relation",
        entity_ids: input.entityIds ?? null,
        include_high_risk: Boolean(input.includeHighRisk),
      }),
    }));
  }

  async getReviewBatch(batchId: string, signal?: AbortSignal): Promise<{batch: ReviewBatch; revision: string}> {
    return this.json(await this.request(this.base(`/learning/review/${encodeURIComponent(batchId)}`), {signal}));
  }

  async confirmReview(batchId: string, input: {expectedRevision: string; selectedIds: string[]; reviewState?: "confirmed" | "rejected"; allowHighRisk?: boolean; requestId?: string}): Promise<{batch: ReviewBatch; revision: string; operation_id: string; updated: string[]; duplicate?: boolean}> {
    return this.json(await this.request(this.base(`/learning/review/${encodeURIComponent(batchId)}/confirm`), {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        request_id: input.requestId ?? uuid4(),
        expected_revision: input.expectedRevision,
        selected_ids: input.selectedIds,
        review_state: input.reviewState ?? "confirmed",
        allow_high_risk: Boolean(input.allowHighRisk),
      }),
    }));
  }

  async undoReview(batchId: string, input: {expectedRevision: string; requestId?: string}): Promise<{operation_id: string; restored: boolean; revision: string; duplicate?: boolean}> {
    return this.json(await this.request(this.base(`/learning/review/${encodeURIComponent(batchId)}/undo`), {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({request_id: input.requestId ?? uuid4(), expected_revision: input.expectedRevision}),
    }));
  }

  async getReference(kind: string, entityId: string, signal?: AbortSignal): Promise<Record<string, unknown>> {
    return this.json(await this.request(this.base(`/learning/references/${encodeURIComponent(kind)}/${encodeURIComponent(entityId)}`), {signal}));
  }

  async listStudyConcepts(options: {
    q?: string;
    cursor?: string | null;
    limit?: number;
    signal?: AbortSignal;
  } = {}): Promise<Page<StudyConcept>> {
    const query = new URLSearchParams();
    if (options.q) query.set("q", options.q);
    if (options.cursor) query.set("cursor", options.cursor);
    if (options.limit) query.set("limit", String(options.limit));
    return this.json(await this.request(this.base(`/study-index/concepts${query.size ? `?${query}` : ""}`), {signal: options.signal}));
  }

  async getStudyConcept(conceptId: string, signal?: AbortSignal): Promise<StudyConceptDetail> {
    return this.json(await this.request(this.base(`/study-index/concepts/${encodeURIComponent(conceptId)}`), {signal}));
  }

  async listStudyQuestions(options: {
    q?: string;
    materialId?: string;
    kind?: MaterialKind;
    conceptId?: string;
    cursor?: string | null;
    limit?: number;
    signal?: AbortSignal;
  } = {}): Promise<Page<StudyQuestion>> {
    const query = new URLSearchParams();
    if (options.q) query.set("q", options.q);
    if (options.materialId) query.set("material_id", options.materialId);
    if (options.kind) query.set("kind", options.kind);
    if (options.conceptId) query.set("concept_id", options.conceptId);
    if (options.cursor) query.set("cursor", options.cursor);
    if (options.limit) query.set("limit", String(options.limit));
    return this.json(await this.request(this.base(`/study-index/questions${query.size ? `?${query}` : ""}`), {signal: options.signal}));
  }

  async getStudyQuestion(questionId: string, signal?: AbortSignal): Promise<StudyQuestionDetail> {
    return this.json(await this.request(this.base(`/study-index/questions/${encodeURIComponent(questionId)}`), {signal}));
  }

  async listStudyRelations(options: {
    entityKind?: string;
    entityId?: string;
    reviewState?: "proposed" | "confirmed" | "rejected";
    cursor?: string | null;
    limit?: number;
    signal?: AbortSignal;
  } = {}): Promise<Page<StudyRelation>> {
    const query = new URLSearchParams();
    if (options.entityKind) query.set("entity_kind", options.entityKind);
    if (options.entityId) query.set("entity_id", options.entityId);
    if (options.reviewState) query.set("review_state", options.reviewState);
    if (options.cursor) query.set("cursor", options.cursor);
    if (options.limit) query.set("limit", String(options.limit));
    return this.json(await this.request(this.base(`/study-index/relations${query.size ? `?${query}` : ""}`), {signal: options.signal}));
  }

  async reviewStudyRelation(relationId: string, input: {
    reviewState: "confirmed" | "rejected";
    expectedRevision: string;
    requestId?: string;
  }): Promise<StudyRelation & {duplicate: boolean; revision: string}> {
    return this.json(await this.request(this.base(`/study-index/relations/${encodeURIComponent(relationId)}`), {
      method: "PATCH",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        request_id: input.requestId ?? uuid4(),
        expected_revision: input.expectedRevision,
        review_state: input.reviewState,
      }),
    }));
  }

  async reviewStudySignal(signalId: string, input: {
    reviewState: "confirmed" | "rejected";
    expectedRevision: string;
    requestId?: string;
  }): Promise<StudySignal & {duplicate: boolean; revision: string}> {
    return this.json(await this.request(this.base(`/study-index/signals/${encodeURIComponent(signalId)}`), {
      method: "PATCH",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        request_id: input.requestId ?? uuid4(),
        expected_revision: input.expectedRevision,
        review_state: input.reviewState,
      }),
    }));
  }

  async createStudyRelation(input: {
    from: {kind: string; id: string};
    to: {kind: string; id: string};
    predicate: StudyRelation["predicate"];
    sourceRefs: SourceAnchor[];
    expectedRevision: string;
    requestId?: string;
  }): Promise<StudyRelation & {duplicate: boolean; revision: string}> {
    return this.json(await this.request(this.base("/study-index/relations"), {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        request_id: input.requestId ?? uuid4(),
        expected_revision: input.expectedRevision,
        from: input.from,
        to: input.to,
        predicate: input.predicate,
        source_refs: input.sourceRefs,
      }),
    }));
  }

  async getSource(anchorId: string, signal?: AbortSignal): Promise<SourceResolution> {
    return this.json(await this.request(this.base(`/sources/${encodeURIComponent(anchorId)}`), {signal}));
  }

  async getWrongBookLink(entryId: string, signal?: AbortSignal): Promise<WrongLinkView> {
    return this.json(await this.request(this.base(`/wrong-book/${encodeURIComponent(entryId)}/links`), {signal}));
  }

  async setWrongBookLink(entryId: string, input: {
    questionId: string | null;
    conceptIds: string[];
    expectedRevision: string;
    requestId?: string;
  }): Promise<WrongLinkView & {duplicate?: boolean}> {
    return this.json(await this.request(this.base(`/wrong-book/${encodeURIComponent(entryId)}/links`), {
      method: "PUT",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        request_id: input.requestId ?? uuid4(),
        expected_revision: input.expectedRevision,
        question_id: input.questionId,
        concept_ids: input.conceptIds,
      }),
    }));
  }

  async addQuestionToWrongBook(questionId: string, input: {
    expectedRevision: string;
    note?: string;
    studentAnswer?: string;
    requestId?: string;
  }): Promise<{entry: Record<string, unknown>; entry_id: string; link: WrongQuestionLink; revision: string; attempts_added: 0; duplicate?: boolean}> {
    return this.json(await this.request(this.base(`/study-index/questions/${encodeURIComponent(questionId)}/wrong-entry`), {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        request_id: input.requestId ?? uuid4(),
        expected_revision: input.expectedRevision,
        note: input.note ?? "",
        student_answer: input.studentAnswer ?? "",
      }),
    }));
  }

  async getLearningStructure(signal?: AbortSignal): Promise<{
    course: CourseTreeView;
    semantics: MaterialSemanticsOverview;
  }> {
    return this.json(await this.request(this.base("/learning/structure"), {signal}));
  }

  async getCourseTree(signal?: AbortSignal): Promise<CourseTreeView> {
    return this.json(await this.request(this.base("/learning/course"), {signal}));
  }

  async applyCourseCommands(input: {
    requestId?: string;
    expectedRevision: string;
    commands: Array<Record<string, unknown>>;
  }): Promise<CourseTreeView & {duplicate?: boolean}> {
    return this.json(await this.request(this.base("/learning/course/commands"), {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        request_id: input.requestId ?? uuid4(),
        expected_revision: input.expectedRevision,
        commands: input.commands,
      }),
    }));
  }

  async getMaterialSemantics(signal?: AbortSignal): Promise<MaterialSemanticsOverview> {
    return this.json(await this.request(this.base("/learning/material-semantics"), {signal}));
  }

  async applyMaterialSemantics(input: {
    requestId?: string;
    expectedRevision: string;
    commands: Array<Record<string, unknown>>;
  }): Promise<MaterialSemanticsOverview & {duplicate?: boolean}> {
    return this.json(await this.request(this.base("/learning/material-semantics/commands"), {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        request_id: input.requestId ?? uuid4(),
        expected_revision: input.expectedRevision,
        commands: input.commands,
      }),
    }));
  }

  async listMaterialItems(signal?: AbortSignal): Promise<{items: MaterialItemView[]; revision: string}> {
    return this.json(await this.request(this.base("/material-items"), {signal}));
  }

  async createMaterialItem(input: {
    kind: MaterialKind;
    title: string;
    note?: string;
    materialIds: string[];
    expectedMetaRevision: string;
    requestId?: string;
  }): Promise<MaterialItemResult> {
    return this.json(await this.request(this.base("/material-items"), {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        request_id: input.requestId ?? uuid4(),
        expected_meta_revision: input.expectedMetaRevision,
        kind: input.kind,
        title: input.title,
        note: input.note ?? "",
        material_ids: input.materialIds,
      }),
    }));
  }

  async updateMaterialItem(itemId: string, input: {
    title?: string;
    note?: string;
    kind?: MaterialKind;
    materialIds?: string[];
    position?: number;
    expectedMetaRevision: string;
    requestId?: string;
  }): Promise<MaterialItemResult> {
    return this.json(await this.request(this.base(`/material-items/${encodeURIComponent(itemId)}`), {
      method: "PATCH",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        request_id: input.requestId ?? uuid4(),
        expected_meta_revision: input.expectedMetaRevision,
        ...(input.title !== undefined ? {title: input.title} : {}),
        ...(input.note !== undefined ? {note: input.note} : {}),
        ...(input.kind !== undefined ? {kind: input.kind} : {}),
        ...(input.materialIds !== undefined ? {material_ids: input.materialIds} : {}),
        ...(input.position !== undefined ? {position: input.position} : {}),
      }),
    }));
  }

  async deleteMaterialItem(itemId: string, input: {
    expectedMetaRevision: string;
    requestId?: string;
  }): Promise<{deleted_item_id: string; meta_revision: string; kept_material_ids: string[]; duplicate?: boolean}> {
    return this.json(await this.request(this.base(`/material-items/${encodeURIComponent(itemId)}`), {
      method: "DELETE",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        request_id: input.requestId ?? uuid4(),
        expected_meta_revision: input.expectedMetaRevision,
      }),
    }));
  }

  async updateMaterialPresentation(materialId: string, input: {
    displayName?: string | null;
    note?: string;
    expectedMetaRevision: string;
    requestId?: string;
  }): Promise<{material_id: string; presentation: MaterialPresentation; meta_revision: string; duplicate?: boolean}> {
    return this.json(await this.request(this.base(`/materials/${encodeURIComponent(materialId)}/presentation`), {
      method: "PATCH",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        request_id: input.requestId ?? uuid4(),
        expected_meta_revision: input.expectedMetaRevision,
        ...(input.displayName !== undefined ? {display_name: input.displayName} : {}),
        ...(input.note !== undefined ? {note: input.note} : {}),
      }),
    }));
  }

  async getMaterialTextPreview(materialId: string, cursor?: string | null, limit = 30,
    citation?: Pick<SourceRef, "block_id" | "text_revision" | "material_revision">): Promise<MaterialTextPreview> {
    const query = new URLSearchParams({limit: String(limit)});
    if (cursor) query.set("cursor", cursor);
    if (citation) {
      query.set("block_id", citation.block_id);
      query.set("text_revision", citation.text_revision);
      query.set("material_revision", citation.material_revision);
    }
    return this.json(await this.request(this.base(`/materials/${encodeURIComponent(materialId)}/text-preview?${query}`)));
  }

  async getItemTextPreview(itemId: string, cursor?: string | null, limit = 100): Promise<ItemTextPreview> {
    const query = new URLSearchParams({limit: String(limit)});
    if (cursor) query.set("cursor", cursor);
    return this.json(await this.request(this.base(`/material-items/${encodeURIComponent(itemId)}/text-preview?${query}`)));
  }

  async confirmTextbook(
    preview: MaterialTextPreview, acceptPartial: boolean, reviewedPages: number[], requestId: string,
    expectedFormulaDigest?: string | null,
  ): Promise<{text_revision: string}> {
    return this.json(await this.request(this.base(`/materials/${encodeURIComponent(preview.material_id)}/text-revisions/confirm-textbook`), {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({request_id: requestId, expected_text_revision: preview.text_revision,
        expected_material_revision: preview.material_revision, base_signature: preview.effective_text_signature,
        accept_partial: acceptPartial, reviewed_pages: reviewedPages,
        ...(expectedFormulaDigest ? {expected_formula_digest: expectedFormulaDigest} : {})}),
    }));
  }

  async decideFormulaLine(materialId: string, page: number, input: {
    requestId: string; expectedMaterialRevision: string; expectedFormulaRevision: string;
    lineId: string; decision: "keep" | "replace" | "exclude" | "unresolved" | "auto"; text?: string | null;
  }): Promise<{page: FormulaReviewPage; confirmation_digest: string | null}> {
    return this.json(await this.request(this.base(
      `/materials/${encodeURIComponent(materialId)}/formula-review/${page}/decisions`), {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({request_id: input.requestId, expected_material_revision: input.expectedMaterialRevision,
        expected_formula_review_revision: input.expectedFormulaRevision, line_id: input.lineId,
        decision: input.decision, ...(input.text !== undefined ? {text: input.text} : {})}),
    }));
  }

  async saveMaterialText(
    materialId: string,
    input: {
      expectedTextRevision: string;
      expectedMaterialRevision: string;
      baseSignature: string;
      blocks: TextBlockEdit[];
      followup?: "none" | "update";
      requestId?: string;
      signal?: AbortSignal;
    },
  ): Promise<MaterialTextSaveResult> {
    return this.json(await this.request(this.base(`/materials/${encodeURIComponent(materialId)}/text-revisions`), {
      method: "PUT",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        request_id: input.requestId ?? uuid4(),
        expected_text_revision: input.expectedTextRevision,
        expected_material_revision: input.expectedMaterialRevision,
        base_signature: input.baseSignature,
        blocks: input.blocks,
        followup: input.followup ?? "none",
      }),
      signal: input.signal,
    }));
  }

  async restoreMaterialText(
    materialId: string,
    input: {
      expectedTextRevision: string;
      expectedMaterialRevision: string;
      baseSignature: string;
      requestId?: string;
      signal?: AbortSignal;
    },
  ): Promise<MaterialTextSaveResult> {
    return this.json(await this.request(this.base(`/materials/${encodeURIComponent(materialId)}/text-revisions/restore`), {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        request_id: input.requestId ?? uuid4(),
        expected_text_revision: input.expectedTextRevision,
        expected_material_revision: input.expectedMaterialRevision,
        base_signature: input.baseSignature,
      }),
      signal: input.signal,
    }));
  }

  async saveItemText(
    itemId: string,
    input: {
      expectedItemRevision: string;
      expectedPreviewRevision: string;
      members: {
        materialId: string;
        expectedTextRevision: string;
        expectedMaterialRevision: string;
        baseSignature: string;
        blocks: TextBlockEdit[];
      }[];
      requestId?: string;
      signal?: AbortSignal;
    },
  ): Promise<ItemTextSaveResult> {
    return this.json(await this.request(this.base(`/material-items/${encodeURIComponent(itemId)}/text-revisions`), {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        request_id: input.requestId ?? uuid4(),
        expected_item_revision: input.expectedItemRevision,
        expected_preview_revision: input.expectedPreviewRevision,
        members: input.members.map((row) => ({
          material_id: row.materialId,
          expected_text_revision: row.expectedTextRevision,
          expected_material_revision: row.expectedMaterialRevision,
          base_signature: row.baseSignature,
          blocks: row.blocks,
        })),
      }),
      signal: input.signal,
    }));
  }

  examRowImageUrl(materialId: string, row: ExamRow, context: boolean): string {
    return this.base(`/materials/${encodeURIComponent(materialId)}/pages/${row.page}/exam-rows/${encodeURIComponent(row.id)}/image${context ? "?context=true" : ""}`);
  }

  regionImageUrl(materialId: string, jobId: string, targetId: string): string {
    return this.base("/materials/" + encodeURIComponent(materialId) + "/document-visual-jobs/" +
      encodeURIComponent(jobId) + "/regions/" + encodeURIComponent(targetId) + "/image");
  }

  formulaPreviewUrl(materialId: string, occurrence: string, revision?: string | null): string {
    const url = this.base('/materials/' + encodeURIComponent(materialId) + '/formula-objects/' + encodeURIComponent(occurrence) + '/preview');
    return revision ? url + '?parse_revision=' + encodeURIComponent(revision) : url;
  }

  fileUrl(materialId: string, download = false): string {
    return this.base(`/materials/${encodeURIComponent(materialId)}/file${download ? "?download=true" : ""}`);
  }

  documentAssetUrl(materialId: string, parseRevision: string, assetId: string): string {
    return this.base(
      `/materials/${encodeURIComponent(materialId)}/document-parses/${encodeURIComponent(parseRevision)}/assets/${encodeURIComponent(assetId)}`,
    );
  }

  async createIndexBuild(input: {
    requestId?: string; expectedCatalogRevision: string; materialIds: string[];
    indexTypes: ("retrieval" | "study")[]; retrievalBudget?: Record<string, unknown> | null;
    studyBudget?: Record<string, unknown> | null; allowPartialMaterialIds?: string[]; signal?: AbortSignal;
  }): Promise<IndexBuildView> {
    return this.json(await this.request(this.base("/index-builds"), {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        request_id: input.requestId ?? uuid4(), expected_catalog_revision: input.expectedCatalogRevision,
        material_ids: input.materialIds, index_types: input.indexTypes,
        retrieval_budget: input.retrievalBudget ?? null, study_budget: input.studyBudget ?? null,
        ...(input.allowPartialMaterialIds?.length ? {allow_partial_material_ids: input.allowPartialMaterialIds} : {}),
      }), signal: input.signal,
    }));
  }

  async getIndexBuild(buildId: string, signal?: AbortSignal): Promise<IndexBuildView> {
    return this.json(await this.request(this.base(`/index-builds/${encodeURIComponent(buildId)}`), {signal}));
  }

  async resumeIndexBuild(buildId: string, input: {retrievalBudget?: Record<string, unknown>; studyBudget?: Record<string, unknown>}): Promise<IndexBuildView> {
    return this.json(await this.request(this.base(`/index-builds/${encodeURIComponent(buildId)}/resume`), {
      method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({request_id: uuid4(),
        retrieval_budget: input.retrievalBudget, study_budget: input.studyBudget}),
    }));
  }

  async getDocumentRepairSummary(signal?: AbortSignal): Promise<DocumentRepairSummary> {
    return this.json(await this.request(this.base("/document-repair/summary"), {signal}));
  }

  async markDocumentPage(input: {
    requestId?: string; materialId: string; expectedMaterialRevision: string;
    expectedSourceSha256: string; expectedParseRevision: string | null;
    expectedParseIdentity?: string; expectedEffectiveTextSignature?: string;
    locator: {page?: number; slide?: number}; action: "mark" | "unmark"; reason?: string;
    signal?: AbortSignal;
  }) {
    return this.json(await this.request(this.base("/document-repair/marks"), {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        request_id: input.requestId ?? uuid4(), material_id: input.materialId,
        expected_material_revision: input.expectedMaterialRevision,
        expected_source_sha256: input.expectedSourceSha256,
        expected_parse_revision: input.expectedParseRevision,
        locator: input.locator, action: input.action,
        reason: input.reason ?? "user_marked_missed",
        expected_parse_identity: input.expectedParseIdentity,
        expected_effective_text_signature: input.expectedEffectiveTextSignature,
      }), signal: input.signal,
    }));
  }

  async startDocumentRepair(input: {
    requestId?: string; expectedSummaryVersion: string; budget: Record<string, unknown>;
    materialIds?: string[]; signal?: AbortSignal;
  }): Promise<{job: JobView; duplicate: boolean}> {
    return this.json(await this.request(this.base("/document-repair"), {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        request_id: input.requestId ?? uuid4(), expected_summary_version: input.expectedSummaryVersion,
        budget: input.budget, ...(input.materialIds ? {material_ids: input.materialIds} : {}),
      }), signal: input.signal,
    }));
  }

  async getDocumentRepair(jobId: string, signal?: AbortSignal): Promise<DocumentRepairBatch> {
    return this.json(await this.request(this.base(`/document-repair/${encodeURIComponent(jobId)}`), {signal}));
  }

  async resumeDocumentRepair(jobId: string, input: {requestId?: string; budget: Record<string, unknown>; signal?: AbortSignal}): Promise<{job: JobView; duplicate: boolean}> {
    return this.json(await this.request(this.base(`/document-repair/${encodeURIComponent(jobId)}/resume`), {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({request_id: input.requestId ?? uuid4(), budget: input.budget}), signal: input.signal,
    }));
  }

  async getDocumentPreview(materialId: string, cursor?: string | null, limit = 30, signal?: AbortSignal, page?: number, includeCandidate = false): Promise<DocumentPreview> {
    const query = new URLSearchParams({limit: String(limit)});
    if (cursor) query.set("cursor", cursor);
    if (page) query.set("page", String(page));
    if (includeCandidate) query.set("include_candidate", "true");
    return this.json(await this.request(this.base(`/materials/${encodeURIComponent(materialId)}/document-preview?${query}`), {signal}));
  }

  async getItemDocumentPreview(itemId: string, cursor?: string | null, limit = 30, signal?: AbortSignal): Promise<ItemDocumentPreview> {
    const query = new URLSearchParams({limit: String(limit)});
    if (cursor) query.set("cursor", cursor);
    return this.json(await this.request(this.base(`/material-items/${encodeURIComponent(itemId)}/document-preview?${query}`), {signal}));
  }

  async reviewDocumentPage(
    materialId: string,
    input: {
      requestId?: string;
      expectedMaterialRevision: string;
      expectedSourceSha256: string;
      expectedParseRevision: string | null;
      expectedEffectiveTextSignature: string;
      locator: {page?: number; slide?: number};
      action: "confirm" | "edit_and_confirm" | "exclude" | "adopt_candidate" | "adopt_region" | "revoke_candidate" | ExamRowAction;
      examText?: string;
      examAttribution?: ExamAttribution;
      replaceRowId?: string;
      acceptPartial?: boolean;
      candidateId?: string;
      expectedPageReviewRevision?: string;
      blocks?: TextBlockEdit[];
      signal?: AbortSignal;
    },
  ): Promise<PageReviewResult> {
    return this.json(await this.request(this.base(`/materials/${encodeURIComponent(materialId)}/pages/review`), {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        request_id: input.requestId ?? uuid4(),
        expected_material_revision: input.expectedMaterialRevision,
        expected_source_sha256: input.expectedSourceSha256,
        expected_parse_revision: input.expectedParseRevision,
        expected_effective_text_signature: input.expectedEffectiveTextSignature,
        locator: input.locator,
        action: input.action,
        ...(input.candidateId ? {candidate_id: input.candidateId} : {}),
        ...(input.examText !== undefined ? {exam_text: input.examText} : {}),
        ...(input.examAttribution ? {exam_attribution: input.examAttribution} : {}),
        ...(input.replaceRowId ? {replace_row_id: input.replaceRowId} : {}),
        ...(input.acceptPartial !== undefined ? {accept_partial: input.acceptPartial} : {}),
        ...(input.expectedPageReviewRevision !== undefined ? {expected_page_review_revision: input.expectedPageReviewRevision} : {}),
        ...(input.blocks ? {blocks: input.blocks} : {}),
      }),
      signal: input.signal,
    }));
  }

  async getDocumentStatus(materialId: string, signal?: AbortSignal): Promise<DocumentStatus> {
    return this.json(
      await this.request(
        this.base(`/materials/${encodeURIComponent(materialId)}/document-status`),
        {signal},
      ),
    );
  }

  async getDocumentPolicy(signal?: AbortSignal): Promise<DocumentPolicy> {
    return this.json(await this.request(this.base("/document-policy"), {signal}));
  }

  async updateDocumentPolicy(input: {
    expectedRevision: string;
    autoRepairAfterParse: boolean;
    requestId?: string;
    signal?: AbortSignal;
  }): Promise<DocumentPolicy> {
    return this.json(await this.request(this.base("/document-policy"), {
      method: "PUT",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        request_id: input.requestId ?? uuid4(),
        expected_revision: input.expectedRevision,
        auto_repair_after_parse: input.autoRepairAfterParse,
      }),
      signal: input.signal,
    }));
  }

  async getDocumentCapabilities(signal?: AbortSignal): Promise<DocumentCapabilities> {
    return this.json(
      await this.request(this.base("/document-capabilities"), {signal}),
    );
  }

  async createDocumentParseJob(
    materialId: string,
    input: {
      expectedMaterialRevision: string;
      expectedEffectiveTextSignature: string;
      engineRequest: DocumentEngineRequest;
      scope: "all" | "pages";
      pages?: number[];
      force: boolean;
      allowFallback: boolean;
      maxPages?: number | null;
      autoRepairAfterParse?: boolean | null;
      autoRepairBudget?: Record<string, unknown>;
      requestId?: string;
      signal?: AbortSignal;
    },
  ): Promise<DocumentParseResult> {
    return this.json(
      await this.request(
        this.base(`/materials/${encodeURIComponent(materialId)}/document-parse-jobs`),
        {
          method: "POST",
          headers: {"Content-Type": "application/json"},
          body: JSON.stringify({
            request_id: input.requestId ?? uuid4(),
            expected_material_revision: input.expectedMaterialRevision,
            expected_effective_text_signature: input.expectedEffectiveTextSignature,
            engine_request: input.engineRequest,
            scope: input.scope,
            pages: input.pages ?? [],
            force: input.force,
            allow_fallback: input.allowFallback,
            max_pages: input.maxPages ?? null,
            ...(input.autoRepairAfterParse !== undefined && input.autoRepairAfterParse !== null
              ? {auto_repair_after_parse: input.autoRepairAfterParse}
              : {}),
            ...(input.autoRepairBudget ? {auto_repair_budget: input.autoRepairBudget} : {}),
          }),
          signal: input.signal,
        },
      ),
    );
  }

  async createDocumentVisualJob(
    materialId: string,
    input: {
      expectedMaterialRevision: string;
      expectedEffectiveTextSignature: string;
      baseParseRevision: string;
      modelRef: {profile_id: string; model_id: string; fingerprint: string};
      targets?: {page: number; asset_id: string | null; bbox: number[] | null}[];
      selection?: {
        mode: "selected" | "all_problems" | "failed";
        targets?: {page: number; asset_id?: string | null; bbox?: number[] | null; occurrence_id?: string; region_only?: boolean}[];
        prior_job_id?: string | null;
      };
      force?: boolean;
      budget?: Budget;
      maxCalls?: number;
      maxOutputTokensPerCall?: number;
      maxReservedOutputTokens?: number;
      requestId?: string;
      signal?: AbortSignal;
    },
  ): Promise<DocumentParseResult> {
    return this.json(
      await this.request(
        this.base(`/materials/${encodeURIComponent(materialId)}/document-visual-jobs`),
        {
          method: "POST",
          headers: {"Content-Type": "application/json"},
          body: JSON.stringify({
            request_id: input.requestId ?? uuid4(),
            expected_material_revision: input.expectedMaterialRevision,
            expected_effective_text_signature: input.expectedEffectiveTextSignature,
            base_parse_revision: input.baseParseRevision,
            model_ref: input.modelRef,
            ...(input.targets ? {targets: input.targets} : {}),
            ...(input.selection ? {selection: input.selection} : {}),
            force: Boolean(input.force),
            ...(input.budget ? {budget: input.budget} : {}),
            ...(input.maxCalls !== undefined ? {max_calls: input.maxCalls} : {}),
            ...(input.maxOutputTokensPerCall !== undefined ? {max_output_tokens_per_call: input.maxOutputTokensPerCall} : {}),
            ...(input.maxReservedOutputTokens !== undefined ? {max_reserved_output_tokens: input.maxReservedOutputTokens} : {}),
          }),
          signal: input.signal,
        },
      ),
    );
  }

  async createDocumentVisualEdit(
    materialId: string,
    parseRevision: string,
    input: {
      expectedMaterialRevision: string;
      expectedEffectiveTextSignature: string;
      edits: {page: number; text: string}[];
      requestId?: string;
      signal?: AbortSignal;
    },
  ): Promise<DocumentParseResult> {
    return this.json(
      await this.request(
        this.base(
          `/materials/${encodeURIComponent(materialId)}/document-parses/${encodeURIComponent(parseRevision)}/visual-edits`,
        ),
        {
          method: "POST",
          headers: {"Content-Type": "application/json"},
          body: JSON.stringify({
            request_id: input.requestId ?? uuid4(),
            expected_material_revision: input.expectedMaterialRevision,
            expected_effective_text_signature: input.expectedEffectiveTextSignature,
            edits: input.edits,
          }),
          signal: input.signal,
        },
      ),
    );
  }

  async getDocumentCandidate(
    materialId: string,
    parseRevision: string,
    cursor?: string | null,
    limit = 30,
    signal?: AbortSignal,
  ): Promise<DocumentCandidate> {
    const query = new URLSearchParams({limit: String(limit)});
    if (cursor) query.set("cursor", cursor);
    return this.json(
      await this.request(
        this.base(
          `/materials/${encodeURIComponent(materialId)}/document-parses/${encodeURIComponent(parseRevision)}?${query}`,
        ),
        {signal},
      ),
    );
  }

  async adoptDocumentCandidate(
    materialId: string,
    parseRevision: string,
    input: {
      expectedMaterialRevision: string;
      expectedDocumentStateRevision: string;
      expectedTextRevision: string;
      expectedEffectiveTextSignature: string;
      candidateParseRevision?: string;
      manualAction: "preserve_manual" | "replace_manual";
      confirmReplaceManual: boolean;
      followup?: "none" | "update";
      reviewAck?: {
        artifact_sha256: string;
        visual_artifact_sha256?: string | null;
        accepted_issue_codes: string[];
      };
      requestId?: string;
      signal?: AbortSignal;
    },
  ): Promise<DocumentAdoptResult> {
    return this.json(
      await this.request(
        this.base(
          `/materials/${encodeURIComponent(materialId)}/document-parses/${encodeURIComponent(parseRevision)}/adopt`,
        ),
        {
          method: "POST",
          headers: {"Content-Type": "application/json"},
          body: JSON.stringify({
            request_id: input.requestId ?? uuid4(),
            expected_material_revision: input.expectedMaterialRevision,
            expected_document_state_revision: input.expectedDocumentStateRevision,
            expected_text_revision: input.expectedTextRevision,
            expected_effective_text_signature: input.expectedEffectiveTextSignature,
            candidate_parse_revision: input.candidateParseRevision ?? parseRevision,
            manual_action: input.manualAction,
            confirm_replace_manual: input.confirmReplaceManual,
            followup: input.followup ?? "none",
            review_ack: input.reviewAck
              ? {
                  artifact_sha256: input.reviewAck.artifact_sha256,
                  visual_artifact_sha256: input.reviewAck.visual_artifact_sha256 ?? null,
                  accepted_issue_codes: input.reviewAck.accepted_issue_codes,
                  issue_codes: input.reviewAck.accepted_issue_codes,
                }
              : null,
          }),
          signal: input.signal,
        },
      ),
    );
  }

  async getParsed(materialId: string, cursor?: string | null): Promise<ParsedView> {
    const query = cursor ? `?cursor=${encodeURIComponent(cursor)}` : "";
    return this.json(await this.request(this.base(`/materials/${encodeURIComponent(materialId)}/parsed${query}`)));
  }

  async getChunks(materialId: string, cursor?: string | null): Promise<ChunkView> {
    const query = cursor ? `?cursor=${encodeURIComponent(cursor)}` : "";
    return this.json(
      await this.request(this.base(`/materials/${encodeURIComponent(materialId)}/retrieval-chunks${query}`)),
    );
  }

  async upload(input: {
    kind: MaterialKind;
    files: File[];
    expectedRevision: string;
    replacements?: { file_index: number; material_id: string; expected_material_revision: string }[];
    fileMetadata?: { file_index: number; display_name?: string | null; note?: string }[];
    itemId?: string | null;
    itemExpectedRevision?: string | null;
    newItem?: {title: string; note?: string} | null;
    autoRepairAfterParse?: boolean | null;
    coursewareStrategy?: "all_pages" | "problem_pages";
    coursewareBudget?: object | null;
    requestId?: string;
    signal?: AbortSignal;
  }): Promise<{ materials: MaterialView[]; job: JobView | null; catalog_revision: string; meta_revision: string; items: MaterialItemView[]; metadata?: Record<string, unknown>; duplicate?: boolean }> {
    const form = new FormData();
    for (const file of input.files) form.append("files", file, file.name);
    form.append("kind", input.kind);
    if (input.coursewareStrategy) form.append("courseware_strategy", input.coursewareStrategy);
    if (input.coursewareBudget) form.append("courseware_budget", JSON.stringify(input.coursewareBudget));
    form.append("request_id", input.requestId ?? uuid4());
    form.append("expected_revision", input.expectedRevision);
    if (input.replacements && input.replacements.length) {
      form.append("replacements", JSON.stringify(input.replacements));
    }
    if (input.fileMetadata && input.fileMetadata.length) {
      form.append("file_metadata_json", JSON.stringify(input.fileMetadata));
    }
    if (input.itemId) {
      form.append("item_id", input.itemId);
      if (input.itemExpectedRevision) form.append("item_expected_revision", input.itemExpectedRevision);
    }
    if (input.newItem) form.append("new_item", JSON.stringify(input.newItem));
    if (input.autoRepairAfterParse !== undefined && input.autoRepairAfterParse !== null) {
      form.append("auto_repair_after_parse", input.autoRepairAfterParse ? "true" : "false");
    }
    return this.json(
      await this.request(this.base("/materials/upload"), {
        method: "POST",
        body: form,
        signal: input.signal,
      }),
    );
  }

  async deleteMaterial(input: {
    materialId: string;
    expectedRevision: string;
    expectedMaterialRevision: string;
    requestId?: string;
  }): Promise<{
    material_id: string;
    deleted: boolean;
    catalog_revision: string;
    rebuild_job: JobView | null;
    knowledge_state: "empty" | "queued" | "failed";
  }> {
    return this.json(
      await this.request(this.base(`/materials/${encodeURIComponent(input.materialId)}`), {
        method: "DELETE",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          request_id: input.requestId ?? uuid4(),
          expected_revision: input.expectedRevision,
          expected_material_revision: input.expectedMaterialRevision,
        }),
      }),
    );
  }

  async listJobs(kind?: "retrieval_index" | "lecture_clean" | "lecture_emphasis" | "study_index" | "page_reprocess" | "document_parse" | "document_visual" | "document_batch_repair" | "manual_index_build" | "document_prepare" | "manual_index_build", options: {cursor?: string | null; signal?: AbortSignal} = {}): Promise<Page<JobView>> {
    const query = new URLSearchParams({limit: "100", active_first: "true"});
    if (kind) query.set("kind", kind);
    if (options.cursor) query.set("cursor", options.cursor);
    return this.json(await this.request(this.base(`/jobs?${query}`), {signal: options.signal}));
  }

  async getJob(jobId: string): Promise<{ job: JobView }> {
    return this.json(await this.request(this.base(`/jobs/${encodeURIComponent(jobId)}`)));
  }

  async cancelJob(jobId: string, expectedRevision: string): Promise<{ job: JobView; duplicate: boolean }> {
    return this.json(
      await this.request(this.base(`/jobs/${encodeURIComponent(jobId)}/cancel`), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ request_id: uuid4(), expected_revision: expectedRevision }),
      }),
    );
  }

  async retryJob(jobId: string, expectedRevision: string, budget?: Record<string, unknown>): Promise<{ job: JobView }> {
    return this.json(
      await this.request(this.base(`/jobs/${encodeURIComponent(jobId)}/retry`), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          request_id: uuid4(),
          expected_revision: expectedRevision,
          ...(budget ? {budget} : {}),
        }),
      }),
    );
  }

  async createIndexJob(
    kbName: string,
    expectedRevision: string,
    mode: "retry" | "rebuild",
    failedJobId?: string,
    budget?: Record<string, unknown>,
  ): Promise<{ job: JobView | null; noop: boolean }> {
    return this.json(
      await this.request(this.base(`/knowledge/${encodeURIComponent(kbName)}/index-jobs`), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          request_id: uuid4(),
          expected_revision: expectedRevision,
          mode,
          failed_job_id: failedJobId ?? null,
          ...(budget ? {budget} : {}),
        }),
      }),
    );
  }

  async reprocessPages(
    materialId: string,
    pages: number[],
    expectedMaterialRevision: string,
    options?: {
      selection?: {mode: "selected" | "all_problems" | "failed"; targets?: {page: number}[]; prior_job_id?: string | null};
      force?: boolean;
      budget?: Budget | Record<string, unknown>;
    },
  ): Promise<{job: JobView; duplicate: boolean}> {
    return this.json(
      await this.request(this.base(`/materials/${encodeURIComponent(materialId)}/pages/reprocess`), {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({
          request_id: uuid4(),
          expected_material_revision: expectedMaterialRevision,
          // `pages` and `selection` are mutually exclusive on the wire. New
          // callers provide the normalized selection; old callers still send
          // pages only and keep the historical behavior.
          ...(options?.selection ? {selection: options.selection} : {pages}),
          mode: "ocr",
          force: Boolean(options?.force),
          ...(options?.budget ? {budget: options.budget} : {}),
        }),
      }),
    );
  }

  async repairPreview(expectedRevision: string): Promise<RepairPreview> {
    return this.json(
      await this.request(this.base("/materials/repair-preview"), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ expected_revision: expectedRevision }),
      }),
    );
  }

  async repair(input: {
    expectedRevision: string;
    previewRevision: string;
    requestId?: string;
  }): Promise<{
    repaired: number;
    catalog_revision: string;
    remaining_differences: RepairDifference[];
    index_rebuilt: false;
    message: string;
  }> {
    return this.json(
      await this.request(this.base("/materials/repair"), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          request_id: input.requestId ?? uuid4(),
          expected_revision: input.expectedRevision,
          preview_revision: input.previewRevision,
          action: "sync_raw_from_materials",
        }),
      }),
    );
  }
}

export function studyLabel(value: string, t: (key: string) => string): string {
  const labels: Record<string, string> = {
    queued: "subjectWorkbench.studyValue.queued",
    running: "subjectWorkbench.studyValue.running",
    completed: "subjectWorkbench.studyValue.completed",
    failed: "subjectWorkbench.studyValue.failed",
    cancelled: "subjectWorkbench.studyValue.cancelled",
    interrupted: "subjectWorkbench.studyValue.interrupted",
    current: "subjectWorkbench.studyValue.current",
    stale: "subjectWorkbench.studyValue.stale",
    source_deleted: "subjectWorkbench.studyValue.source_deleted",
    complete: "subjectWorkbench.studyValue.complete",
    incomplete: "subjectWorkbench.studyValue.incomplete",
    located: "subjectWorkbench.studyValue.located",
    legacy_unlocated: "subjectWorkbench.studyValue.legacy_unlocated",
    untracked: "subjectWorkbench.studyValue.untracked",
    missed: "subjectWorkbench.studyValue.missed",
    repeated: "subjectWorkbench.studyValue.repeated",
    basic: "subjectWorkbench.studyValue.basic",
    mastered: "subjectWorkbench.studyValue.mastered",
  };
  return labels[value] ? t(labels[value]) : value;
}

export function sourceFileUrl(client: SubjectWorkbenchClient, anchor: SourceAnchor): string {
  const url = client.fileUrl(anchor.material_id);
  if (anchor.page != null) return `${url}#page=${anchor.page}`;
  if (anchor.slide != null) return `${url}#slide=${anchor.slide}`;
  return `${url}#block=${encodeURIComponent(anchor.block_id)}`;
}

export type DocumentRepairTarget = {
  target_id: string;
  material_id: string;
  material_revision: string;
  source_sha256: string;
  parse_revision: string | null;
  parse_identity: string;
  locator: {page: number | null; slide: number | null};
  page: number | null;
  slide: number | null;
  reasons: string[];
  category: string;
  review_state: string;
  filename: string;
  marked: boolean;
};

export type DocumentRepairSummary = {
  version: string;
  files: {
    material_id: string; filename: string; material_revision: string; source_sha256: string;
    parse_revision: string | null; parse_identity: string; capability: string; blockers: string[];
    unit_count: number; target_count: number; counts: Record<string, number>; units: DocumentRepairTarget[];
    marked_count: number; stale_marked_count: number;
  }[];
  targets: DocumentRepairTarget[];
  counts: Record<string, number>;
  target_count: number;
  budget_estimate: Record<string, unknown>;
  total_pages: number;
  subject_id: string;
  read_only: boolean;
};

export type DocumentRepairBatch = {
  job: JobView;
  results: {target_id: string; material_id: string; filename?: string; page: number | null; slide: number | null; status: string; reason: string; reasons: string[]}[];
  budget: Record<string, unknown>;
};
