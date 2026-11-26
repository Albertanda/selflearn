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
  }[];
  recovered_alternatives?: Record<string, CoursewareFigure>;
  animations?: {id:string;width:number;height:number}[];
  figures: CoursewareFigure[];
  figure_edits: Record<string, {
    revision?: string;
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
  preparation_error?: string;
};
