import type { CoursewareFigure } from "@/components/subjects/materials/CoursewareFigures";
export type Region = {
  kind: "text" | "formula" | "image";
  text?: string;
  bbox?: number[] | null;
  occurrence_ids: string[];
  reason?: string;
};
export type Reading = {
  page: number;
  slide_id?: string;
  text: string;
  selected: string;
  issues: string[];
  notices?: string[];
  reading_regions?: Region[];
  continuous_readings?: string[];
};
export type Difference = {
  code: string;
  bbox?: number[];
  quoted_text?: string;
  transcript_text?: string;
  observed_difference?: string;
};
export type Option = {
  text: string;
  method: string;
  evidence?: {
    bbox?: number[];
  };
};
export type SemanticIssue = {
  issue_id: string;
  quarantine?: boolean;
  status: "pending" | "resolved" | "auto_corrected";
  reading: string;
  alternative: string;
  reading_source: string;
  reading_evidence?: { method: string; candidate_id: string; text_sha256: string };
  alternative_source: string;
  reason: string;
  evidence: { source: string; sha256: string }[];
  start?: number | null;
  bbox?: number[] | null;
  applied?: boolean;
};
export type ReceiptQuote = {
  receipt_sha256: string;
  spans: {start: number; end: number; text: string}[];
  context: string;
  json_paths?: string[];
};
/** Map a textarea's UTF-16, LF-normalized selection to offsets in the unchanged receipt. */
export function receiptSelection(
  source: ReceiptQuote["spans"][number], selectionStart: number, selectionEnd: number,
): {start: number; end: number} | null {
  if (selectionEnd <= selectionStart) return null;
  const chars = Array.from(source.text);
  let offset = 0, start: number | undefined;
  for (let i = 0; i <= chars.length; i++) {
    if (offset === selectionStart) start = source.start + i;
    if (offset === selectionEnd) return start === undefined ? null : {start, end: source.start + i};
    if (i === chars.length || offset > selectionEnd) return null;
    if (chars[i] === "\r" && chars[i + 1] === "\n") i++;
    offset += chars[i].length;
  }
  return null;
}

/** A repeated quotation must be resolved by position, not by guessing the first match. */
export function findReceiptQuotes(source: ReceiptQuote["spans"][number], quote: string) {
  const matches: {start:number; end:number; context:string}[] = [];
  if (!quote.trim()) return matches;
  const chars = Array.from(source.text);
  const size = Array.from(quote).length;
  let utf16Start = 0;
  let codepointStart = 0;
  while (utf16Start < source.text.length) {
    const pos = source.text.indexOf(quote, utf16Start);
    if (pos < 0) break;
    const at = codepointStart + Array.from(source.text.slice(utf16Start, pos)).length;
    matches.push({start:source.start+at, end:source.start+at+size,
      context:chars.slice(Math.max(0, at-14), at+size+14).join("")});
    const step = chars[at].length;
    utf16Start = pos + step;
    codepointStart = at+1;
  }
  return matches;
}

export type FocusExcerpt = {
  excerpt_id: string;
  question_id: string;
  source_quote: ReceiptQuote;
};
export type FocusQuestion = {
  common_reference?: string;
  id: string;
  zh?: string;
  text: string;
  status: string;
  detail?: string;
  unbound_observations?: {role: string; label: string; bbox?: number[]}[];
};
export type FocusReview = {
  excerptable?: FocusExcerpt[];
  protocol_issue?: string;
  assessment_origin?: string;
  wire_prompt?: {system: string; user: string};
  cache_key?: string;
  question?: string;
  questions?: FocusQuestion[];
  delivery?: string;
  wire_status?: string;
  reason?: string;
  bbox?: number[];
  usage?: { actual_input_tokens?: number | null; actual_output_tokens?: number | null };
};
export type FigureClaim = {
  review_instruction?: string;
  review_instruction_code?: "coast_page_side" | "coast_compass";
  source_quote?: ReceiptQuote;
  uncertainty?: string[];
  origin?: "receipt_structured" | "receipt_prose" | "manual_excerpt";
  claim_id: string;
  text: string;
  question?: string;
  question_id?: string;
  location_status: "verified" | "coarse" | "unverified";
  adoption_mode?: "direct" | "review_source" | "blocked";
  historical_decision?: boolean;
  evidence_scope?: "exact" | "panel" | "crop";
  review_bbox?: number[];
  adoptable: boolean;
  bbox?: number[];
};
export type FigureAlternative = CoursewareFigure & {
  superseded_assessment?: boolean;
  candidate_id: string;
  applicable: boolean;
  claims: FigureClaim[];
  focus_review?: FocusReview;
};
export type ClaimDecision = {
  source_reviewed?: boolean;
  candidate_id: string;
  action: string;
  text?: string;
  location_status?: string;
};
export type PageDetails = {
  semantic_issues?: SemanticIssue[];
  page: number;
  revision: string;
  receipt_recovery?: {
    classification: string;
  } | null;
  selected: string;
  differences: Difference[];
  candidates: Record<string, Option>;
  coverage_regions: {
    region_id: string;
    bbox?: number[];
    expected: string;
    context?: string;
    crop_text?: string;
    historical_crop_unverified?: boolean;
    receipt_needs_review?: boolean;
    reason?: string;
    source?: string;
  }[];
  content_regions?: {region_id:string;kind:string;status:string;source:string;expected?:string;reason?:string}[];
  same_crop_readings?: Record<string,{material_id:string; filename:string; page:number; figure_id:string; other_readings:string[]; this_readings:string[]}[]>;
  figure_alternatives?: Record<string, FigureAlternative[]>;
  historical_figure_alternatives?: FigureAlternative[];
  focus_reviews?: FocusReview[];
  recovered_alternatives?: Record<string, CoursewareFigure>;
  animations?: {id:string;width:number;height:number}[];
  figures: CoursewareFigure[];
  figure_edits: Record<string, {
    revision?: string;
    reading_reviews?: Record<string,{action:string; text:string}>;
    claim_reviews?: Record<string, ClaimDecision>;
    relation_reviews?: Record<string, {action:string; text:string}>;
    text?: string;
    action: string;
  }>;
};
export type Summary = {
  gap_pages: number[];
  critical_pages: number[];
  layout_pages: number[];
  available: boolean;
  revision: string;
  total_pages: number;
  pending_count: number;
  pages: {
    page: number;
    pending: boolean;
  }[];
  initial_window?: {
    revision: string;
    offset: number;
    pages: Reading[];
  };
  published_revision?: string;
  has_unlocated_manual?: boolean;
  presentation?: boolean;
  layout_reference?: string;
  comparison_reference?: {sha256:string;pages:number;verified_pages:number};
  preparation_error?: string;
};
