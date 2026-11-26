// DL-03 document pair wire types. UI-free so node tests can inspect exact DTOs.
import type {MaterialView} from "@/lib/subject-workbench";

export type DocumentPairFormat = "pdf" | "pptx";
export type DocumentPairRelationship = "same_content" | "different_revision";
export type DocumentPairState =
  | "paired"
  | "needs_alignment"
  | "aligned"
  | "needs_review"
  | "ready"
  | "stale"
  | "unavailable"
  | "dissolved";

export type DocumentPairVariant = {
  variant_id: string;
  material_id: string;
  format: DocumentPairFormat;
  material_revision: string;
  source_sha256: string;
  relationship: DocumentPairRelationship;
  note: string;
  available: boolean;
  availability_reason: string | null;
  filename: string | null;
  display_name: string | null;
};

export type DocumentPairAlignmentSummary = {
  available: boolean;
  stale: boolean;
  revision: string | null;
  source_set_digest?: string;
  algorithm_version?: string;
  confirmed: number;
  proposed: number;
  ambiguous: number;
  unmatched: number;
  total: number;
  confirmed_at?: string | null;
};

export type DocumentPairView = {
  document_id: string;
  title: string;
  revision: string;
  state: DocumentPairState;
  ready: boolean;
  reasons: string[];
  role: "paired_document";
  primary_variant_id: string | null;
  primary_material_id: string | null;
  primary_format: DocumentPairFormat | null;
  primary_title: string | null;
  primary_available: boolean;
  effective_material_id: string | null;
  effective_text_revision: string | null;
  fused: boolean;
  fusion_publication_id?: string | null;
  fusion_publication?: DocumentFusionPublication | null;
  relationship: DocumentPairRelationship;
  variants: DocumentPairVariant[];
  alignment: DocumentPairAlignmentSummary;
  note: string;
  created_at: string | null;
  updated_at: string | null;
  dissolved_at: string | null;
  index_rule: "primary_only_no_fusion" | "effective_only";
  index_notice: string;
  collection_revision?: string;
};

export type DocumentPairSourceUnit = {
  variant_id: string;
  material_id: string;
  material_revision: string;
  source_sha256: string;
  unit_id: string;
  physical_number: number;
  unit_kind: "page" | "slide";
  parser_position: number | null;
  hidden: boolean | null;
  slide_id?: string | null;
  slide_order?: number | null;
  relationship_id?: string | null;
  parse_signature: string;
  parse_revision?: string | null;
  text_revision: string;
  text_signature: string;
  media_type?: string | null;
  status: "recognized" | "not_recognized" | "unprocessed" | "empty" | "failed" | "unknown" | "missing" | "excluded";
  reason: string;
  text_basis: "adopted" | "parse_candidate" | "source_structure" | "none";
  text: string;
  text_preview: string;
  structural_text: string;
  candidate_text: string;
  adopted_text: string;
  candidate_blocks: number;
  source_facts: {
    has_text: boolean | null;
    has_visual: boolean | null;
    has_visible_content: boolean | null;
    content_kind: string;
    facts_known: boolean | null;
    text_chars: number | null;
  };
  quality_status: string | null;
  quality_reason: string | null;
};

export type DocumentPairSourceView = {
  variant_id: string;
  material_id: string;
  format: DocumentPairFormat;
  filename: string | null;
  display_name: string | null;
  available: boolean;
  availability_reason: string | null;
  material_revision: string;
  source_sha256: string;
  parse_status: string;
  parse_signature: string | null;
  parse_revision: string | null;
  text_revision: string;
  effective_text_signature: string;
  text_origin: string;
  user_edited: boolean;
  total: number | null;
  unit_count: number;
  coverage: "complete" | "partial" | "unknown";
  units: DocumentPairSourceUnit[];
  notes: string[];
};

export type DocumentPairSourcesView = {
  document_id: string;
  source_set_digest: string | null;
  coverage: "complete" | "partial" | "unknown";
  sources: {pdf?: DocumentPairSourceView; pptx?: DocumentPairSourceView};
  document_revision: string;
  collection_revision: string;
  primary_variant_id: string | null;
  effective_material_id: string | null;
  fused?: boolean;
  fusion_publication_id?: string | null;
  index_notice: string;
};

export type DocumentPairAlignmentSource = {
  variant_id: string;
  material_id: string;
  material_revision: string;
  source_sha256: string;
  unit_id: string;
  physical_number: number;
  unit_kind: "page" | "slide";
  parser_position: number | null;
  hidden: boolean | null;
  parse_signature: string;
  text_signature: string;
  text_revision: string;
  bbox: [number, number, number, number] | null;
  media_type?: string | null;
  text_basis?: string | null;
};

export type DocumentPairAlignmentUnit = {
  logical_unit_id: string;
  unit_order: number;
  relation: "one_to_one" | "one_to_many" | "many_to_one" | "unmatched";
  status: "proposed" | "confirmed" | "ambiguous" | "stale";
  sources: DocumentPairAlignmentSource[];
  // Null coordinates only occur in an unsaved manual draft; server requires four numbers.
  region_links?: {order: number; pdf_unit_id: string; pptx_unit_id: string;
    pdf_bbox: [number | null, number | null, number | null, number | null]}[];
  evidence: {kind?: string; score?: number; reason?: string; [key: string]: unknown}[];
  reasons: string[];
};

export type DocumentPairAlignment = {
  alignment_id: string;
  document_id: string;
  revision: string;
  source_set_digest: string;
  algorithm_version: string;
  units: DocumentPairAlignmentUnit[];
  summary: {
    total: number;
    one_to_one: number;
    one_to_many: number;
    many_to_one: number;
    unmatched: number;
    proposed: number;
    ambiguous: number;
    confirmed: number;
  };
  generated_at: string;
  confirmed_at: string | null;
};

export type DocumentPairAlignmentView = {
  document_id: string;
  document_revision: string;
  collection_revision: string;
  available: boolean;
  stale: boolean;
  source_set_digest: string | null;
  alignment: DocumentPairAlignment | null;
  summary: DocumentPairAlignmentSummary;
  state: DocumentPairState;
};

export type DocumentPairPlanResult = {
  preview?: boolean;
  selected_counts?: Record<string, number>;
  document: DocumentPairView;
  alignment: DocumentPairAlignment;
  collection_revision: string;
  duplicate: boolean;
};

export type DocumentPairSaveResult = DocumentPairPlanResult;

export function pairMaterialTitle(material: MaterialView): string {
  return material.presentation?.display_name || material.filename;
}

export function pairVariantLabel(format: DocumentPairFormat): string {
  return format === "pdf" ? "PDF" : "PPTX";
}

export function pairStateLabelKey(state: DocumentPairState): string {
  return `subjectDocumentPairs.state_${state}`;
}

export function pairRelationLabelKey(relation: string): string {
  return `subjectDocumentPairs.relation_${relation}`;
}

export function pairSourceStatusKey(status: string): string {
  return `subjectDocumentPairs.sourceStatus_${status}`;
}

export function alignmentHasUnresolved(alignment: DocumentPairAlignment | null): boolean {
  if (!alignment) return true;
  return alignment.units.some(unit => unit.status !== "confirmed");
}


// DL-04 fusion wire types. A candidate is evidence, never an adoption.
export type DocumentFusionSourceRef = {
  variant_id: string;
  material_id: string;
  material_revision: string;
  source_sha256: string;
  unit_id: string;
  physical_number: number;
  unit_kind: "page" | "slide";
  bbox: [number, number, number, number] | null;
  region_order: number;
};

export type DocumentFusionCandidate = {
  candidate_id: string;
  segment_id: string;
  logical_unit_id: string;
  variant_id: string;
  method: string;
  reading_origin?: {engine?: string; model?: string; configuration?: string; artifact_sha256?: string};
  parser_origin?: {engine?: string; model_version?: string; parser_signature?: string; artifact_sha256?: string};
  source_unit_refs: DocumentFusionSourceRef[];
  source_signature: string;
  text: string;
  math_structure: Record<string, unknown> | null;
  quality_flags: string[];
  quality_assessment?: DocumentQualityAssessment;
  baseline_revision: string;
  quality_job_id?: string | null;
  quality_review_id?: string | null;
  quality_scope?: "region" | "full_page" | string | null;
  quality_evidence?: {image_ref?: string | null; crop_hash?: string | null; full_image_hash?: string | null} | null;
  region_id?: string | null;
  regions?: {region_id: string; order?: number | null}[];
  raw_text_sha256?: string | null;
  image_crop_hash?: string | null;
  image_full_hash?: string | null;
  machine_reviewed?: boolean;
  review_id?: string | null;
};

export type DocumentFusionConflict = {
  conflict_id: string;
  logical_unit_id: string;
  segment_id: string;
  candidate_ids: string[];
  category: string;
  critical: boolean;
  reason: string;
  state: "unresolved" | "resolved" | "stale";
  selected_candidate_ids: string[];
};

export type DocumentFusionSelection = {
  segment_id: string;
  text: string;
  decision: "equivalent" | "source_supported" | "user_selected" | "user_edited";
  decision_basis: string;
  source_candidate_ids: string[];
  source_regions: DocumentFusionSourceRef[];
  user_confirmed: boolean;
  baseline_revision: string;
};

export type DocumentFusionSegment = {
  segment_id: string;
  logical_unit_id: string;
  segment_order: number;
  relation: string;
  alignment_status: string;
  sources: DocumentFusionSourceRef[];
  region_links: {order: number; pdf_unit_id: string; pptx_unit_id: string;
    pdf_bbox: [number, number, number, number] | null}[];
  source_readiness?: Record<string,string>;
  candidates: DocumentFusionCandidate[];
  conflicts: DocumentFusionConflict[];
  selection: DocumentFusionSelection | null;
  pending_reason: string;
};

export type DocumentFusionUnit = {
  logical_unit_id: string;
  unit_order: number;
  relation: string;
  alignment_status: string;
  eligible: boolean;
  coverage: string;
  segments: DocumentFusionSegment[];
  reasons: string[];
  region_links: {order: number; pdf_unit_id: string; pptx_unit_id: string;
    pdf_bbox: [number, number, number, number] | null}[];
};

export type DocumentFusionPublication = {
  publication_id: string;
  document_id: string;
  effective_material_id: string;
  text_revision: string;
  provenance_revision: string;
  alignment_revision: string;
  fusion_revision: string;
  source_set_digest: string;
  content_digest: string;
  coverage: Record<string, unknown>;
  conflicts: DocumentFusionConflict[];
  status: "complete" | "partial";
  quality_summary?: DocumentQualitySummary;
  quality_pending?: DocumentQualityIssue[];
  body_sha256: string;
  display_name: string;
  created_at: string;
  derivation_kind: "paired_fusion";
};

export type DocumentFusionView = {
  document_id: string;
  document_revision: string;
  collection_revision: string;
  fusion_revision: string;
  available: boolean;
  stale: boolean;
  alignment_revision: string | null;
  source_set_digest: string | null;
  content_digest: string | null;
  candidate_digest: string | null;
  quality_summary?: DocumentQualitySummary;
  summary: {
    logical_units: number; segments: number; selected_segments: number;
    pending_segments: number; unresolved_critical_conflicts: number;
    unresolved_conflicts: number; coverage: string;
    publication_blockers?: {segment_id:string; pages:{format:string; page:number}[]}[];
    quality_summary?: DocumentQualitySummary; quality_complete?: boolean; quality_pending?: boolean;
    definite_gap?: number; suspected_gap?: number; unknown_quality?: number;
  };
  units: DocumentFusionUnit[];
  publication: DocumentFusionPublication | null;
  publication_current: boolean;
  previous_choices?: {revision: string; segment_id: string; selection: DocumentFusionSelection}[];
  publication_history: DocumentFusionPublication[];
  selection_events?: {event: string; logical_unit_id?: string; segment_id?: string; candidate_id?: string | null;
    request_id?: string; actor?: string; at?: string}[];
  quality_imports?: Record<string, unknown>;
  quality_confirmations?: Record<string, unknown>;
  manual_text_revision?: string | null;
  latest_visual_job?: DocumentFusionJob | null;
  document_state: string;
  index_notice: string;
};

export type DocumentFusionJob = {
  job_id: string;
  document_id: string;
  status: "queued" | "running" | "completed" | "failed" | "cancelled";
  phase: string;
  coverage: Record<string, number | string>;
  targets: {target_id: string; segment_id: string; format: string; status: string;
    has_image?: boolean; physical_number?: number;
    diagnostic_code: string | null; text: string | null; cache_hit: boolean}[];
  error: string | null;
};


export type DocumentFusionProvenance = {
  document_id: string;
  publication: DocumentFusionPublication;
  sidecar: Record<string, unknown>;
  material_id: string;
  segments: {
    logical_unit_id: string; segment_id: string;
    output_span: {start: number; end: number; unit: "codepoint"};
    decision: string; decision_basis: string; user_confirmed: boolean;
    source_regions: DocumentFusionSourceRef[];
    region_links: {order: number; pdf_unit_id: string; pptx_unit_id: string;
      pdf_bbox: [number, number, number, number] | null}[];
    conflicts: DocumentFusionConflict[];
  }[];
  pending: {logical_unit_id: string; segment_id: string; reason: string; sources: DocumentFusionSourceRef[]}[];
  coverage: Record<string, unknown>;
};

// DQ-01 quality DTOs. Legacy adoption coverage remains separate.
export type DocumentQualityIssue = {
  issue_id: string;
  code: string;
  region_id: string | null;
  candidate_span: {start: number; end: number; unit: "codepoint"} | null;
  quoted_text: string | null;
  observed_difference: string;
  certainty: "observed" | "uncertain";
  evidence_refs: string[];
  requires_review: boolean;
};

export type DocumentQualityAssessment = {
  schema_version: number;
  assessment_id: string;
  policy_version: string;
  inventory_digest: string;
  candidate_digest: string;
  candidate_id?: string;
  coverage_state: "unchecked" | "covered" | "definite_gap" | "suspected_gap" | "unknown";
  fidelity_state: "unchecked" | "disputed" | "machine_reviewed" | "unknown";
  confirmation_state: "unconfirmed" | "user_confirmed";
  reviewed_scope: string[];
  region_matches?: {
    region_id: string;
    candidate_span: {start: number; end: number; unit: "codepoint"} | null;
    match_kind: "direct" | "machine_proposed" | "user" | "unmapped";
    mapping_evidence: string[];
  }[];
  issues: DocumentQualityIssue[];
  stale: boolean;
  assessed_by: "rule" | "model" | "user" | "legacy_unknown";
};

export type DocumentQualitySummary = {
  total: number; covered: number; definite_gap: number; suspected_gap: number;
  unknown: number; disputed: number; user_confirmed: number; legacy_unknown: number;
  issues: DocumentQualityIssue[]; quality_complete: boolean; quality_pending: boolean;
};

export type DocumentRepairTarget = {
  bbox?: number[] | null;
  user_region?: boolean;
  target_id: string; unit_ref: Record<string, unknown>; region_id: string | null;
  candidate_id?: string | null; segment_id?: string | null;
  action: "reuse" | "locate" | "transcribe" | "verify" | "manual_review";
  reason_codes: string[]; evidence_refs: string[]; depends_on: string[];
  estimated_wire_calls: number; max_single_output: number;
};

export type DocumentRepairPlan = {
  schema_version: number; plan_id: string; owner: string;
  source_refs: Record<string, unknown>[]; expected_revisions: Record<string, unknown>;
  assessment_ids: string[]; policy_version: string;
  targets: DocumentRepairTarget[]; skipped: DocumentRepairTarget[];
  unresolved: DocumentRepairTarget[]; estimates: Record<string, unknown>;
};

// DQ-03 quality-review job products and explicit adoption DTOs.
export type DocumentQualityCandidate = {
  quality_job_id?: string | null;
  candidate_id: string;
  text: string;
  source_ref: Record<string, unknown>;
  target_id?: string | null;
  segment_id?: string | null;
  region_id?: string | null;
  regions?: {region_id: string; order?: number | null}[];
  image_ref?: string | null;
  image_crop_hash?: string | null;
  image_full_hash?: string | null;
  raw_text_sha256: string;
  machine_reviewed: boolean;
  user_confirmed: boolean;
  adopted: boolean;
  scope?: "region" | "full_page" | string;
  quality_assessment?: DocumentQualityAssessment;
  quality_pending?: boolean;
  quality_reasons?: string[];
  cache_hit?: boolean;
};

export type DocumentQualityReview = {
  review_id: string;
  candidate_id?: string;
  status: "reviewed" | "unresolved";
  coverage_result?: string;
  fidelity_result?: string;
  issues?: DocumentQualityIssue[];
  errors?: string[];
  user_confirmed?: boolean;
  machine_reviewed?: boolean;
};

export type DocumentQualityJob = {
  job_id: string;
  revision: string;
  kind: "document_quality_review";
  status: "queued" | "running" | "completed" | "failed" | "cancelled" | "interrupted";
  phase: string;
  coverage?: Record<string, unknown>;
  error?: {code?: string; message?: string} | null;
  quality_review: {
    batches?: {number:number; target_ids:string[]; step_count:number}[];
    active_batch?: number;
    owner: "material" | "pair";
    owner_id: string;
    plan_id: string;
    targets: {target_id: string; action: string; unit_ref: Record<string, unknown>; region_id?: string | null;
      reason_codes: string[]; bbox?: number[] | null}[];
    steps: {step_id: string; action: string; status: string; error?: string | null;
      evidence?: Record<string, unknown>; image_refs?: string[]}[];
    candidates: DocumentQualityCandidate[];
    reviews: DocumentQualityReview[];
    pending: {target_id: string; step_id?: string; reason: string}[];
    composed?: {text: string; pending?: unknown[]; status?: string} | null;
    budget_summary?: Record<string, unknown> | null;
    warnings?: {code: string; detail?: string}[];
  };
};

export type MaterialQualityView = {
  selected_candidate_id?: string | null;
  schema_version: number;
  material_id: string;
  revision: string;
  candidates: DocumentQualityCandidate[];
  confirmations: Record<string, unknown>;
  pending: Record<string, unknown>[];
};


export type FusionChange = {logical_unit_id: string; segment_id: string} & (
  {action: "select"; candidate_id: string} | {action: "edit"; text: string} | {action: "revoke"}
);
export type FusionBatchResult = Pick<DocumentFusionView, "fusion_revision" | "document_revision" | "summary"> & {
  patches: {logical_unit_id: string; segment_id: string; selection: DocumentFusionSelection | null;
    conflicts: DocumentFusionConflict[]; stale_reviews: string[]}[];
};
