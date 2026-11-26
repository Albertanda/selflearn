import { requestSubjectJson, SubjectActionError, type SubjectRequest } from "@/lib/subject-results";
import { uuid4, type Budget, type JobView, type LectureView } from "@/lib/subject-workbench";

export type LessonMember = {
  lecture_id: string;
  order: number;
  label: string | null;
  note: string;
  activity: "teaching" | "break" | "quiz" | "unspecified";
};
export type Lesson = {
  lesson_id: string;
  subject_id: string;
  revision: string;
  title: string;
  date: string | null;
  note: string;
  members: LessonMember[];
  created_at: string;
  updated_at: string;
  dissolved_at: string | null;
  projection_only?: boolean;
};
export type LessonSource = Omit<LectureView, "origin" | "revision" | "raw_revision" | "raw_sha256" | "created_at" | "updated_at"> & {
  origin: LectureView["origin"] | null;
  revision: string | null;
  raw_revision: string | null;
  raw_sha256: string | null;
  created_at: string | null;
  updated_at: string | null;
  record_available: boolean;
  source_file_name: string | null;
  assigned_lesson_id: string | null;
  source_available: boolean;
  source_reason: string | null;
  audio_available: boolean;
  audio_reason: string | null;
  raw_available: boolean;
  clean_available: boolean;
};
export type LessonPage = {items: Lesson[]; revision: string; next_cursor: string | null; projection_only: boolean};
export type LessonSourcePage = {items: LessonSource[]; revision: string; collection_revision: string; next_cursor: string | null};
export type LessonDetail = {lesson: Lesson; collection_revision: string; sources: LessonSource[]};
export type LessonReceipt = {collection_revision: string; lesson?: Lesson; from_lesson?: Lesson; to_lesson?: Lesson; request_id?: string; replayed?: boolean};
export type LessonWrite = {expectedRevision: string; expectedCollectionRevision: string; requestId?: string};

export type LessonSourceSelection = {lecture_id: string; source_kind: "raw" | "clean"; selected_block_ids?: string[]};
export type LessonCoverageCounts = {total_windows: number; successful: number; empty_success: number; failed: number; unprocessed: number};
export type LessonCoverage = {
  members: (LessonCoverageCounts & {lecture_id: string; recording_name?: string; current: boolean; source_available: boolean})[];
  aggregate: LessonCoverageCounts;
  state: "complete" | "partial" | "empty" | "failed" | "stale";
};
export type LessonEvidence = {
  lesson_id: string; lecture_id: string; source_kind: "raw" | "clean"; raw_revision: string;
  clean_revision?: string | null; source_revision: string; block_id: string; quote: string;
  recording_name_at_extraction: string; speaker_verified: false;
  char_range: {start: number; end: number; unit: "codepoint"; scope: "source_text"} | null;
  time_range: {start_ms: number; end_ms: number; accuracy: "chunk" | "segment" | "word"} | null;
};
export type LessonSignal = {
  signal_id: string; generation_id: string; lesson_id: string; topic: string; description: string;
  signal_kind: "emphasis" | "explicit_exam" | "possible_exam" | "past_exam_recollection" | "excluded_exam";
  term: string | null; exam_year: number | null; evidence: LessonEvidence[];
  statement_digest: string; evidence_digest: string; review_state: "proposed" | "confirmed" | "rejected";
  review_digest: string | null; review_revision: string; validity: "current" | "stale" | "source_deleted";
};
export type LessonSignalsView = {items: LessonSignal[]; revision: string; review_set_digest: string; generation_id: string | null; state: string; current: boolean; working_generation_id: string | null};
export type LessonPublication = {
  publication_id: string; generation_id: string; snapshot_hash: string; review_set_digest: string;
  lesson_id: string; material_id: string | null; content_revision: string | null; provenance_revision: string | null;
  coverage: LessonCoverage; status: "complete" | "partial" | "empty" | "stale"; current: boolean; created_at: string;
};
export type LessonPublicationView = {
  revision: string; active_publication: LessonPublication | null;
  working_generation: {generation_id: string; state: string; current: boolean; coverage: LessonCoverage; job_id: string; created_at: string} | null;
  publication_error: {code: string; message: string; retryable?: boolean; generation_id?: string} | null;
  retry_target: {generation_id: string; review_set_digest: string; current: boolean} | null;
  review_set_digest: string; history: LessonPublication[];
};
export type LessonEmphasisView = {
  job: JobView; lesson_id: string; snapshot_hash: string; coverage: LessonCoverage;
  members: {lecture_id: string; source_kind: "raw" | "clean"; source_revision: string; selected_block_ids: string[]}[];
  signals: LessonSignal[]; budget: {budget: Budget; wire_calls: number; actual_input_tokens: number | null; actual_output_tokens: number | null} | null;
  budget_error: {code: string; message: string} | null;
  current: boolean; stop_reason: {code: string; message: string} | null;
  restart_required: boolean; reused_windows: number; generation_id: string | null;
  publication_error?: {code: string; message: string} | null;
};

/** Pure complete-permutation helper shared by drag/drop and keyboard buttons. */
export function reorderLessonMembers(ids: readonly string[], lectureId: string, targetIndex: number): string[] {
  if (new Set(ids).size !== ids.length || !ids.includes(lectureId)
      || !Number.isInteger(targetIndex) || targetIndex < 0 || targetIndex >= ids.length) {
    throw new Error("Invalid lesson member order");
  }
  const next = ids.filter(id => id !== lectureId);
  next.splice(targetIndex, 0, lectureId);
  return next;
}

/** No implicit retries: callers retain the request ID when deliberately replaying a command. */
export class SubjectLessonsClient {
  constructor(private readonly request: SubjectRequest, readonly subjectId: string) {}
  private base(path: string) { return `/api/v1/subjects/${encodeURIComponent(this.subjectId)}${path}`; }
  private async read<T>(path: string, signal?: AbortSignal): Promise<T> {
    return await requestSubjectJson(this.request, this.base(path), {signal}) as unknown as T;
  }
  private async write<T = LessonReceipt>(path: string, method: string, payload: Record<string, unknown>, requestId?: string): Promise<T> {
    return await requestSubjectJson(this.request, this.base(path), {
      method, headers: {"Content-Type": "application/json"},
      body: JSON.stringify({...payload, request_id: requestId ?? uuid4()}),
    }) as unknown as T;
  }
  private revisions(input: LessonWrite) {
    return {expected_revision: input.expectedRevision, expected_collection_revision: input.expectedCollectionRevision};
  }
  listLessons(cursor?: string | null, signal?: AbortSignal): Promise<LessonPage> {
    const query = new URLSearchParams({limit: "100"});
    if (cursor) query.set("cursor", cursor);
    return this.read(`/lessons?${query}`, signal);
  }
  getLesson(id: string, signal?: AbortSignal): Promise<LessonDetail> {
    return this.read(`/lessons/${encodeURIComponent(id)}`, signal);
  }
  listSources(assigned = false, cursor?: string | null, signal?: AbortSignal): Promise<LessonSourcePage> {
    const query = new URLSearchParams({limit: "100"});
    query.set("assigned", String(assigned));
    if (cursor) query.set("cursor", cursor);
    return this.read(`/lesson-sources?${query}`, signal);
  }
  async listAll(signal?: AbortSignal): Promise<{lessons: LessonPage; sources: LessonSourcePage}> {
    const collect = async <T extends {items: unknown[]; revision: string; next_cursor: string | null}>(read: (cursor: string | null) => Promise<T>): Promise<T> => {
      let cursor: string | null = null;
      let result: T | null = null;
      const items: unknown[] = [];
      const seen = new Set<string>();
      for (let index = 0; index < 1000; index++) {
        const page = await read(cursor);
        if (result && page.revision !== result.revision) throw new SubjectActionError("课时列表已变化，请刷新后重试。", "http", {status: 409});
        items.push(...page.items);
        result = {...page, items};
        if (!page.next_cursor) return result;
        if (seen.has(page.next_cursor)) break;
        seen.add(page.next_cursor);
        cursor = page.next_cursor;
      }
      throw new SubjectActionError("课时列表分页异常，请刷新后重试。", "protocol");
    };
    const [lessons, assigned, ungrouped] = await Promise.all([
      collect(cursor => this.listLessons(cursor, signal)),
      collect(cursor => this.listSources(true, cursor, signal)),
      collect(cursor => this.listSources(false, cursor, signal)),
    ]);
    if ([assigned, ungrouped].some(page => lessons.revision !== page.collection_revision)) throw new SubjectActionError("课时归属已变化，请刷新后重试。", "http", {status: 409});
    return {lessons, sources: {...ungrouped, items: [...assigned.items, ...ungrouped.items]}};
  }
  create(input: {expectedRevision: string; title: string; date: string | null; note: string; requestId?: string}) {
    return this.write("/lessons", "POST", {expected_revision: input.expectedRevision, title: input.title, date: input.date, note: input.note}, input.requestId);
  }
  update(id: string, input: LessonWrite & {title: string; date: string | null; note: string}) {
    return this.write(`/lessons/${encodeURIComponent(id)}`, "PATCH", {...this.revisions(input), title: input.title, date: input.date, note: input.note}, input.requestId);
  }
  add(id: string, lectureIds: string[], input: LessonWrite) {
    return this.write(`/lessons/${encodeURIComponent(id)}/members`, "POST", {...this.revisions(input), members: lectureIds.map(lecture_id => ({lecture_id}))}, input.requestId);
  }
  remove(id: string, lectureIds: string[], input: LessonWrite) {
    return this.write(`/lessons/${encodeURIComponent(id)}/members/remove`, "POST", {...this.revisions(input), lecture_ids: lectureIds}, input.requestId);
  }
  reorder(id: string, lectureIds: string[], input: LessonWrite) {
    return this.write(`/lessons/${encodeURIComponent(id)}/member-order`, "PUT", {...this.revisions(input), lecture_ids: lectureIds}, input.requestId);
  }
  move(input: {fromLessonId: string; toLessonId: string; expectedFromRevision: string; expectedToRevision: string; expectedCollectionRevision: string; lectureId: string; position: number; requestId?: string}) {
    return this.write("/lessons/move-member", "POST", {
      from_lesson_id: input.fromLessonId, to_lesson_id: input.toLessonId,
      expected_from_revision: input.expectedFromRevision, expected_to_revision: input.expectedToRevision,
      expected_collection_revision: input.expectedCollectionRevision, lecture_id: input.lectureId, position: input.position,
    }, input.requestId);
  }
  dissolve(id: string, input: LessonWrite) {
    return this.write(`/lessons/${encodeURIComponent(id)}/dissolve`, "POST", this.revisions(input), input.requestId);
  }

  getEmphasis(id: string, signal?: AbortSignal): Promise<{result: LessonEmphasisView | null}> {
    return this.read(`/lessons/${encodeURIComponent(id)}/emphasis`, signal);
  }
  getEmphasisJob(jobId: string, signal?: AbortSignal): Promise<LessonEmphasisView> {
    return this.read(`/lesson-emphasis-jobs/${encodeURIComponent(jobId)}`, signal);
  }
  createEmphasisJob(id: string, input: LessonWrite & {defaultSourceKind?: "raw" | "clean"; selections?: LessonSourceSelection[]; budget?: Record<string, unknown>}) {
    return this.write<LessonEmphasisView>(`/lessons/${encodeURIComponent(id)}/emphasis-jobs`, "POST", {
      ...this.revisions(input), default_source_kind: input.defaultSourceKind ?? "raw",
      ...(input.selections ? {selections: input.selections} : {}), ...(input.budget ? {budget: input.budget} : {}),
    }, input.requestId);
  }
  resumeEmphasisJob(jobId: string, input: {expectedRevision: string; budget: Record<string, unknown>; requestId?: string}) {
    return this.write<LessonEmphasisView>(`/lesson-emphasis-jobs/${encodeURIComponent(jobId)}/resume`, "POST", {
      expected_revision: input.expectedRevision, budget: input.budget,
    }, input.requestId);
  }
  getSignals(id: string, generationId?: string | null, signal?: AbortSignal): Promise<LessonSignalsView> {
    const query = generationId ? `?generation_id=${encodeURIComponent(generationId)}` : "";
    return this.read(`/lessons/${encodeURIComponent(id)}/signals${query}`, signal);
  }
  reviewSignal(id: string, signal: LessonSignal, input: {expectedRevision: string; state: LessonSignal["review_state"]; requestId?: string}) {
    return this.write<LessonSignalsView & {publication?: LessonPublicationView}>(`/lessons/${encodeURIComponent(id)}/signals/${encodeURIComponent(signal.signal_id)}/review`, "PATCH", {
      expected_revision: input.expectedRevision, state: input.state, generation_id: signal.generation_id,
      expected_statement_digest: signal.statement_digest, expected_evidence_digest: signal.evidence_digest,
    }, input.requestId);
  }
  getPublication(id: string, signal?: AbortSignal): Promise<LessonPublicationView> {
    return this.read(`/lessons/${encodeURIComponent(id)}/signal-publication`, signal);
  }
  publishSignals(id: string, input: {expectedRevision: string; generationId: string; expectedReviewSetDigest: string; expectedActivePublicationId: string | null; acceptPartial?: boolean; confirmReplaceActive?: boolean; requestId?: string}) {
    return this.write<LessonPublicationView>(`/lessons/${encodeURIComponent(id)}/signal-publication/${input.acceptPartial ? "accept-partial" : "retry"}`, "POST", {
      expected_revision: input.expectedRevision, generation_id: input.generationId,
      expected_review_set_digest: input.expectedReviewSetDigest,
      ...(input.acceptPartial ? {expected_active_publication_id: input.expectedActivePublicationId, confirm_replace_active: Boolean(input.confirmReplaceActive)} : {}),
    }, input.requestId);
  }
}
