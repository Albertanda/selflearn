"use client";

import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { ArrowLeft, History, ListChecks } from "lucide-react";
import { useTranslation } from "react-i18next";

import { useSubjectUi } from "@/components/subjects/SubjectUiContext";
import { useSubjectDraft } from "@/hooks/useSubjectUiState";

import LectureEmphasisPanel from "./LectureEmphasisPanel";
import type {LectureIndexMode} from "@/lib/subject-workbench";
import AsrJobPanel from "@/components/subjects/AsrJobPanel";
import { apiFetch } from "@/lib/api";
import SubjectTextRenderer from "@/components/subjects/SubjectTextRenderer";
import {
  SubjectActionError,
} from "@/lib/subject-results";
import {
  CleanPreview,
  CleanPreviewBlock,
  cleanPreviewCounts,
  defaultSelectedBlockIds,
  JobView,
  LectureDetail,
  LecturePage,
  LectureSource,
  LectureView,
  SubjectWorkbenchClient,
  toggleSelectedBlock,
} from "@/lib/subject-workbench";

type Props = {
  subjectId: string;
  onPointsChanged: () => void;
  navigation?: ReactNode;
  lessonContent?: ReactNode;
  selectedLectureId?: string | null;
  selectionRequest?: number;
  onLectureSelected?: (lectureId: string | null) => void;
  onLecturesChanged?: () => void;
  onRefresh?: () => Promise<void>;
  onWriteBusyChange?: (busy: boolean) => void;
};

const ACTIVE_JOB = new Set(["queued", "running"]);
const IMPORT_LABEL_KEYS: Record<string, string> = {
  not_imported: "subjectWorkbench.importNotImported",
  saved: "subjectWorkbench.importSaved",
  queued: "subjectWorkbench.importQueued",
  indexing: "subjectWorkbench.importIndexing",
  indexed: "subjectWorkbench.importIndexed",
  failed: "subjectWorkbench.importFailed",
  stale: "subjectWorkbench.importStale",
};
const JOB_STATUS_KEYS: Record<string, string> = {
  queued: "subjectWorkbench.jobQueued",
  running: "subjectWorkbench.jobRunning",
  completed: "subjectWorkbench.jobCompleted",
  failed: "subjectWorkbench.jobFailed",
  cancelled: "subjectWorkbench.jobCancelled",
  interrupted: "subjectWorkbench.jobInterrupted",
};
const DECISION_KEYS: Record<string, string> = {
  keep: "subjectWorkbench.decisionKeep",
  drop: "subjectWorkbench.decisionDrop",
  review: "subjectWorkbench.decisionReview",
};
const REASON_KEYS: Record<string, string> = {
  teaching: "subjectWorkbench.reasonTeaching",
  exam_signal: "subjectWorkbench.reasonExamSignal",
  irrelevant: "subjectWorkbench.reasonIrrelevant",
  noise: "subjectWorkbench.reasonNoise",
  speaker_uncertain: "subjectWorkbench.reasonSpeakerUncertain",
  mixed_content: "subjectWorkbench.reasonMixed",
  context_needed: "subjectWorkbench.reasonContext",
};

function errorMessage(error: unknown, fallback: string): string {
  if (error instanceof SubjectActionError) return error.message;
  if (error instanceof Error && error.message) return error.message;
  return fallback;
}

function sameIds(left: string[], right: string[]): boolean {
  return left.length === right.length && left.every((value, index) => value === right[index]);
}

function jobIsActive(job: JobView | null): boolean {
  return Boolean(job && ACTIVE_JOB.has(job.status));
}

function jobText(job: JobView | null, t: (key: string) => string): string {
  if (!job) return "";
  return t(JOB_STATUS_KEYS[job.status] ?? "subjectWorkbench.statusUnknown");
}

export default function LectureWorkspace({ subjectId, onPointsChanged, navigation, lessonContent, selectedLectureId, selectionRequest, onLectureSelected, onLecturesChanged, onRefresh, onWriteBusyChange }: Props) {
  const { t } = useTranslation();
  const clientRef = useRef(new SubjectWorkbenchClient(apiFetch, subjectId));
  if (clientRef.current.subjectId !== subjectId) {
    clientRef.current = new SubjectWorkbenchClient(apiFetch, subjectId);
  }
  const client = clientRef.current;
  const mounted = useRef(true);
  const generation = useRef(0);
  const [page, setPage] = useState<LecturePage | null>(null);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [mobileDetail, setMobileDetail] = useState(false);
  const listPaneRef = useRef<HTMLDivElement | null>(null);
  const listScroll = useRef(0);
  const selectedIdRef = useRef<string | null>(null);
  const { requestLeave } = useSubjectUi();
  const selectionCallback = useRef(onLectureSelected);
  selectionCallback.current = onLectureSelected;
  const chooseLecture = useCallback((lectureId: string | null) => {
    selectedIdRef.current = lectureId;
    setSelectedId(lectureId);
    selectionCallback.current?.(lectureId);
  }, []);
  const selectLecture = useCallback(async (lectureId: string) => {
    if (lectureId === selectedIdRef.current) {
      // The first row is auto-selected for the desktop detail pane. On a
      // narrow screen that detail is intentionally hidden until the user taps
      // the row, so tapping the already-selected row must still open it.
      setMobileDetail(true);
      return;
    }
    if (!(await requestLeave({ kinds: ["lecture-raw", "lecture-clean"] }))) return;
    listScroll.current = listPaneRef.current?.scrollTop ?? 0;
    setMobileDetail(true);
    chooseLecture(lectureId);
  }, [chooseLecture, requestLeave]);
  const [detail, setDetail] = useState<LectureDetail | null>(null);
  const [rawText, setRawText] = useState("");
  const [preview, setPreview] = useState<CleanPreview | null>(null);
  const [selectedBlocks, setSelectedBlocks] = useState<string[]>([]);
  const [editedText, setEditedText] = useState("");
  const [editedDirty, setEditedDirty] = useState(false);
  const [editorOpen, setEditorOpen] = useState(false);
  const [editorText, setEditorText] = useState("");
  const [pasteOpen, setPasteOpen] = useState(false);
  const [pasteTitle, setPasteTitle] = useState("");
  const [pasteText, setPasteText] = useState("");
  const [cleanJob, setCleanJob] = useState<JobView | null>(null);
  const [importJob, setImportJob] = useState<JobView | null>(null);
  const [studyJob, setStudyJob] = useState<JobView | null>(null);
  const [studyError, setStudyError] = useState("");
  const [busy, setBusy] = useState("");
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const rawDirty = editorOpen && editorText !== rawText;
  const cleanDirty = Boolean(preview) && (
    editedDirty || !sameIds(selectedBlocks, preview?.selected_block_ids ?? [])
  );
  const pasteDirty = pasteOpen && Boolean(pasteText.trim() || pasteTitle.trim());
  const [emphasisOpen, setEmphasisOpen] = useState(false);
  const [indexChoice, setIndexChoice] = useState<{id: string; mode: LectureIndexMode} | null>(null);
  const indexMode = indexChoice && indexChoice.id === detail?.lecture.lecture_id ? indexChoice.mode : "highlights";
  const editedSelectionInvalid = indexMode === "selected_blocks" && Boolean(editedDirty || detail?.clean?.user_edited);
  const resourceId = detail?.lecture.lecture_id ?? selectedId ?? "none";
  useSubjectDraft(
    {
      subjectId,
      kind: "lecture-raw",
      resourceId: detail?.lecture.lecture_id ?? selectedId ?? "none",
      baseVersion: detail?.lecture.raw_revision ?? null,
    },
    rawDirty,
    t("subjectUi.draftLectureRaw"),
  );
  useSubjectDraft(
    {
      subjectId,
      kind: "lecture-clean",
      resourceId: detail?.lecture.lecture_id ?? selectedId ?? "none",
      baseVersion: preview?.clean_revision ?? null,
    },
    cleanDirty,
    t("subjectUi.draftLectureClean"),
  );
  useSubjectDraft(
    {
      subjectId,
      kind: "lecture-paste",
      resourceId: "paste",
      baseVersion: null,
    },
    pasteDirty,
    t("subjectUi.draftLecturePaste"),
  );
  const pollInFlight = useRef(false);
  const writeInFlight = useRef(false);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      generation.current += 1;
    };
  }, []);

  const loadAllRaw = useCallback(async (lectureId: string, revision: string, view: "raw" | "clean" = "raw"): Promise<string> => {
    const rows: string[] = [];
    let cursor: string | null = null;
    const seen = new Set<string>();
    for (let index = 0; index < 1000; index += 1) {
      const page = await client.getLectureText(lectureId, {view, revision, cursor, limit: 100});
      rows.push(...page.blocks.map(block => block.text));
      if (!page.next_cursor) return rows.join("");
      if (seen.has(page.next_cursor)) throw new Error(t("subjectUi.lecturePaginationInvalid"));
      seen.add(page.next_cursor);
      cursor = page.next_cursor;
    }
    throw new Error(t("subjectUi.lecturePaginationTooLong"));
  }, [client, t]);

  const restoreStudyJob = useCallback(async (materialId: string | null, ticket: number, lectureId: string) => {
    if (!materialId) return;
    try {
      const next = await client.getStudyStatus();
      const job = next.latest_job;
      if (!mounted.current || ticket !== generation.current || selectedIdRef.current !== lectureId || !job) return;
      if (job.source_set.some(row => row.material_id === materialId)) {
        setStudyJob(job);
        setStudyError(job.error?.message ?? job.stop_reason?.message ?? "");
      }
    } catch {
      // The lecture import is still usable when the optional study status
      // cannot be read; no job is fabricated or retried by this read.
    }
  }, [client]);

  const loadSelected = useCallback(async (lecture: LectureView) => {
    const ticket = ++generation.current;
    setBusy("detail");
    try {
      const next = await client.getLecture(lecture.lecture_id);
      if (!mounted.current || ticket !== generation.current) return;
      const text = await loadAllRaw(lecture.lecture_id, next.lecture.raw_revision);
      let nextPreview: CleanPreview | null = null;
      if (next.lecture.clean_revision) {
        try {
          nextPreview = await client.getCleanPreview(lecture.lecture_id, next.lecture.clean_revision);
        } catch (failure) {
          if (!(failure instanceof SubjectActionError) || failure.status !== 409) throw failure;
        }
      }
      const savedBody = next.clean?.user_edited && next.lecture.clean_revision
        ? await loadAllRaw(lecture.lecture_id, next.lecture.clean_revision, "clean") : "";
      if (!mounted.current || ticket !== generation.current) return;
      setDetail(next);
      setRawText(text);
      setEditorText(text);
      setPreview(nextPreview);
      setSelectedBlocks(nextPreview ? nextPreview.selected_block_ids : []);
      setEditedText(savedBody);
      setEditedDirty(false);
      setEditorOpen(false);
      setCleanJob(next.clean_job && (jobIsActive(next.clean_job) || ["failed", "cancelled", "interrupted"].includes(next.clean_job.status)) ? next.clean_job : null);
      setImportJob(next.import_job);
      setStudyJob(null);
      setStudyError("");
      void restoreStudyJob(next.lecture.imported_material_id, ticket, lecture.lecture_id);
      setError("");
    } catch (failure) {
      if (mounted.current && ticket === generation.current) setError(errorMessage(failure, t("subjectUi.actionFailed")));
    } finally {
      if (mounted.current && ticket === generation.current) setBusy("");
    }
  }, [client, loadAllRaw, restoreStudyJob, t]);

  const loadPage = useCallback(async (preferredId?: string | null, cursor?: string | null, sourcesCursor?: string | null, append = false, preserveDetail = false) => {
    const selectionAtStart = selectedIdRef.current;
    const generationAtStart = generation.current;
    setBusy("lectures");
    try {
      const next = await client.listLectures({cursor, sourcesCursor, limit: 30});
      if (!mounted.current || client !== clientRef.current) return;
      setPage(previous => append && previous ? {
        ...next,
        items: cursor ? Array.from(new Map([...previous.items, ...next.items].map(item => [item.lecture_id, item])).values()) : previous.items,
        available_sources: sourcesCursor ? Array.from(new Map([...previous.available_sources, ...next.available_sources].map(item => [item.source_id, item])).values()) : previous.available_sources,
        next_cursor: cursor ? next.next_cursor : previous.next_cursor,
        sources_next_cursor: sourcesCursor ? next.sources_next_cursor : previous.sources_next_cursor,
      } : next);
      if (append) return;
      // A clean/import poll can finish while the user switches groups. Refresh
      // the list, but never restore its old selection or replace a newer draft.
      if (selectionAtStart !== selectedIdRef.current || generationAtStart !== generation.current) return;
      const current = preferredId ?? selectedIdRef.current;
      // Group navigation owns the initial selection; a late initial lecture
      // list must not clear the parent's choice or pick a different lesson.
      if (navigation && !current) return;
      if (current && !next.items.some(item => item.lecture_id === current)) {
        const selected = await client.getLecture(current);
        if (!mounted.current || client !== clientRef.current || selectionAtStart !== selectedIdRef.current || generationAtStart !== generation.current) return;
        setPage(previous => previous ? {...previous, items: [selected.lecture, ...previous.items]} : previous);
        if (preserveDetail) return;
        chooseLecture(current);
        await loadSelected(selected.lecture);
        return;
      }
      const nextSelected = next.items.find(item => item.lecture_id === current)?.lecture_id
        ?? (navigation ? null : next.items[0]?.lecture_id)
        ?? null;
      if (preserveDetail && current) return;
      chooseLecture(nextSelected);
      if (nextSelected) {
        const selected = next.items.find(item => item.lecture_id === nextSelected);
        if (selected) await loadSelected(selected);
      } else {
        setDetail(null);
        setRawText("");
        setPreview(null);
        setCleanJob(null);
        setImportJob(null);
      }
    } catch (failure) {
      if (mounted.current) setError(errorMessage(failure, t("subjectUi.actionFailed")));
    } finally {
      if (mounted.current) setBusy("");
    }
  }, [client, loadSelected, chooseLecture, t, Boolean(navigation)]);

  useEffect(() => {
    generation.current += 1;
    setPage(null);
    chooseLecture(null);
    setMobileDetail(false);
    setDetail(null);
    setPreview(null);
    setCleanJob(null);
    setImportJob(null);
    setStudyJob(null);
    setStudyError("");
    setNotice("");
    setError("");
    void loadPage(null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [subjectId]);

  // Group navigation owns the leave guard before changing this controlled ID.
  // The request ticket also invalidates any previous recording's late response.
  useEffect(() => {
    if (selectedLectureId === undefined || selectedLectureId === selectedIdRef.current) return;
    generation.current += 1;
    chooseLecture(selectedLectureId);
    setDetail(null);
    setPreview(null);
    setEmphasisOpen(false);
    setEditorOpen(false);
    setEditedDirty(false);
    setCleanJob(null);
    setImportJob(null);
    setStudyJob(null);
    if (!selectedLectureId) return;
    const row = page?.items.find(item => item.lecture_id === selectedLectureId);
    if (row) void loadSelected(row);
    else {
      const ticket = generation.current;
      void client.getLecture(selectedLectureId).then(next => {
        if (!mounted.current || ticket !== generation.current) return;
        setPage(previous => previous ? {...previous, items: [...previous.items, next.lecture]} : previous);
        void loadSelected(next.lecture);
      }).catch(failure => {
        if (mounted.current && ticket === generation.current) setError(errorMessage(failure, t("subjectUi.actionFailed")));
      });
    }
    // Selection is a command, not a request to reload when page metadata changes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedLectureId]);

  useEffect(() => {
    if (selectionRequest) setMobileDetail(Boolean(selectedLectureId));
    // A repeated click on the selected recording must reopen its mobile pane.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectionRequest]);

  useEffect(() => {
    if (!selectedId || detail?.lecture.lecture_id === selectedId) return;
    const row = page?.items.find(item => item.lecture_id === selectedId);
    if (row) void loadSelected(row);
  }, [selectedId, page, detail, loadSelected]);

  const refreshSelected = useCallback(async () => {
    const row = page?.items.find(item => item.lecture_id === selectedId);
    if (row) await loadSelected(row);
  }, [page, selectedId, loadSelected]);

  // Poll a cleaning task to its real terminal state. The response is never
  // treated as completed just because the POST returned 202.
  useEffect(() => {
    if (!cleanJob || !jobIsActive(cleanJob)) return;
    let cancelled = false;
    const timer = window.setInterval(async () => {
      if (pollInFlight.current || cancelled) return;
      pollInFlight.current = true;
      try {
        const next = await client.getJob(cleanJob.job_id);
        if (cancelled || !mounted.current) return;
        setCleanJob(next.job);
        if (!jobIsActive(next.job)) {
          window.clearInterval(timer);
          if (next.job.status === "completed") {
            setNotice(t("subjectWorkbench.cleanCompleted"));
            await loadPage(next.job.subject_id ? selectedId : selectedId, null, null, false);
          } else if (next.job.status === "failed" || next.job.status === "interrupted") {
            setError(next.job.error?.message ?? t("subjectWorkbench.cleanFailed"));
          }
        }
      } catch (failure) {
        if (!cancelled && mounted.current) setError(errorMessage(failure, t("subjectUi.actionFailed")));
      } finally {
        pollInFlight.current = false;
      }
    }, 1500);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [cleanJob, client, loadPage, selectedId, t]);

  useEffect(() => {
    if (!importJob || !jobIsActive(importJob)) return;
    let cancelled = false;
    const timer = window.setInterval(async () => {
      if (pollInFlight.current || cancelled) return;
      pollInFlight.current = true;
      try {
        const next = await client.getJob(importJob.job_id);
        if (cancelled || !mounted.current) return;
        setImportJob(next.job);
        if (!jobIsActive(next.job)) {
          window.clearInterval(timer);
          if (next.job.status === "completed") setNotice(t(next.job.kind === "document_prepare" ? "subjectWorkbench.importPrepared" : "subjectWorkbench.importSearchable"));
          else if (next.job.error) setError(next.job.error.message);
          await loadPage(selectedId, null, null, false);
        }
      } catch (failure) {
        if (!cancelled && mounted.current) setError(errorMessage(failure, t("subjectUi.actionFailed")));
      } finally {
        pollInFlight.current = false;
      }
    }, 1500);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [importJob, client, loadPage, selectedId, t]);

  useEffect(() => {
    if (!studyJob || !jobIsActive(studyJob)) return;
    let cancelled = false;
    const timer = window.setInterval(async () => {
      try {
        const next = await client.getJob(studyJob.job_id);
        if (cancelled || !mounted.current) return;
        setStudyJob(next.job);
        if (!jobIsActive(next.job)) {
          window.clearInterval(timer);
          if (next.job.status === "completed") setNotice(t("subjectWorkbench.studyBuildCompleted"));
          else if (next.job.error) setStudyError(next.job.error.message);
        }
      } catch {
        // Durable job state is not changed by a transient poll failure.
      }
    }, 1500);
    return () => { cancelled = true; window.clearInterval(timer); };
  }, [studyJob, client, t]);

  async function run(action: string, task: () => Promise<void>) {
    if (writeInFlight.current) return;
    writeInFlight.current = true;
    onWriteBusyChange?.(true);
    setBusy(action);
    setError("");
    setNotice("");
    try {
      await task();
    } catch (failure) {
      if (mounted.current) setError(errorMessage(failure, t("subjectUi.actionFailed")));
    } finally {
      writeInFlight.current = false;
      onWriteBusyChange?.(false);
      if (mounted.current) setBusy("");
    }
  }

  async function registerSource(source: LectureSource) {
    if (!page) return;
    if (!(await requestLeave({kinds: ["lecture-raw", "lecture-clean"]}))) return;
    await run("register", async () => {
      const lecture = await client.registerLecture({
        origin: source.origin,
        expectedRevision: page.revision,
        asrJobId: source.asr_job_id,
        fileIndex: source.file_index,
        legacySourceId: source.source_id,
        title: source.title,
      });
      setMobileDetail(true);
      setNotice(t("subjectWorkbench.sourceRegistered"));
      await loadPage(lecture.lecture_id);
      onLecturesChanged?.();
    });
  }

  async function registerPaste() {
    if (!page || !pasteText.trim()) return;
    if (!(await requestLeave({kinds: ["lecture-raw", "lecture-clean"]}))) return;
    await run("register", async () => {
      const lecture = await client.registerLecture({
        origin: "paste",
        expectedRevision: page.revision,
        text: pasteText,
        title: pasteTitle || t("subjectWorkbench.pasteDefaultTitle"),
      });
      setPasteOpen(false);
      setPasteText("");
      setPasteTitle("");
      setMobileDetail(true);
      setNotice(t("subjectWorkbench.pasteRegistered"));
      await loadPage(lecture.lecture_id);
      onLecturesChanged?.();
    });
  }

  async function saveRaw() {
    if (!detail) return;
    await run("raw", async () => {
      await client.saveRawRevision(detail.lecture.lecture_id, {
        text: editorText,
        expectedRevision: detail.lecture.revision,
      });
      setEditorOpen(false);
      setNotice(t("subjectWorkbench.rawUpdated"));
      await loadPage(detail.lecture.lecture_id);
    });
  }

  async function startClean() {
    if (!detail) return;
    if (cleanDirty && !(await requestLeave({kinds: ["lecture-clean"], resourceId}))) return;
    await run("clean", async () => {
      const result = await client.createCleanJob(detail.lecture.lecture_id, {
        expectedRevision: detail.lecture.revision,
        rawRevision: detail.lecture.raw_revision,
        force: Boolean(preview),
      });
      setCleanJob(result.job);
      setNotice(t("subjectWorkbench.cleanQueued"));
    });
  }

  async function cancelClean() {
    if (!cleanJob) return;
    await run("clean", async () => {
      const result = await client.cancelJob(cleanJob.job_id, cleanJob.revision);
      setCleanJob(result.job);
      setNotice(t("subjectWorkbench.cleanCancelRequested"));
    });
  }

  async function retryClean() {
    if (!cleanJob) return;
    await run("clean", async () => {
      const result = await client.retryJob(cleanJob.job_id, cleanJob.revision);
      setCleanJob(result.job);
    });
  }

  async function savePreview(): Promise<{cleanRevision: string; lectureRevision: string} | null> {
    if (!detail || !preview) return null;
    if (sameIds(selectedBlocks, preview.selected_block_ids) && !editedDirty) {
      return {cleanRevision: preview.clean_revision, lectureRevision: detail.lecture.revision};
    }
    const result = await client.saveCleanRevision(detail.lecture.lecture_id, {
      expectedRevision: detail.lecture.revision,
      baseCleanRevision: preview.clean_revision,
      selectedBlockIds: selectedBlocks,
      editedText: editedDirty || detail.clean?.user_edited ? editedText : null,
    });
    setPreview(await client.getCleanPreview(detail.lecture.lecture_id, result.clean_revision));
    setDetail(previous => previous ? {...previous, lecture: result.lecture,
      clean: previous.clean ? {...previous.clean, user_edited: result.user_edited, clean_revision: result.clean_revision} : previous.clean,
    } : previous);
    setEditedDirty(false);
    setSelectedBlocks(selectedBlocks);
    setNotice(t("subjectWorkbench.draftSaved"));
    return {cleanRevision: result.clean_revision, lectureRevision: result.lecture.revision};
  }

  async function confirmImport() {
    if (!detail || !preview) return;
    // Editing the whole text creates different evidence block identities. Do
    // not save first or silently broaden the user's selected-block scope.
    if (editedSelectionInvalid) {
      setError(t("subjectWorkbench.editedSelectionHint"));
      return;
    }
    if (selectedBlocks.length === 0 && !editedText.trim()) {
      setError(t("subjectWorkbench.noTeachingSelected"));
      return;
    }
    await run("import", async () => {
      const saved = await savePreview();
      if (!saved) return;
      const response = await client.importLecture(detail.lecture.lecture_id, {
        expectedRevision: saved.lectureRevision,
        rawRevision: detail.lecture.raw_revision,
        cleanRevision: saved.cleanRevision,
        confirmTeachingContent: true,
        indexMode,
        indexBlockIds: indexMode === "selected_blocks" ? selectedBlocks : undefined,

      });
      const studyFailure = response.study_error ?? "";
      setImportJob(response.retrieval_job);
      setStudyJob(response.study_job);
      setStudyError("");
      setNotice(t("subjectWorkbench.importSaved"));
      await loadPage(detail.lecture.lecture_id);
      if (!mounted.current) return;
      setImportJob(response.retrieval_job);
      setStudyJob(response.study_job);
      if (studyFailure) setStudyError(studyFailure);
    });
  }

  async function retryImport() {
    if (!importJob) return;
    await run("import", async () => {
      const result = await client.retryJob(importJob.job_id, importJob.revision);
      setImportJob(result.job);
      setNotice(t(importJob.kind === "document_prepare" ? "subjectWorkbench.prepareRetryQueued" : "subjectWorkbench.indexRetryQueued"));
    });
  }

  async function retryStudy() {
    if (!studyJob) return;
    await run("study-retry", async () => {
      const result = await client.retryJob(studyJob.job_id, studyJob.revision);
      setStudyJob(result.job);
      setStudyError("");
      setNotice(t("subjectWorkbench.studyRetryQueued"));
    });
  }

  async function togglePaste() {
    if (pasteOpen && pasteDirty
        && !(await requestLeave({kinds: ["lecture-paste"], resourceId: "paste"}))) return;
    if (pasteOpen) {
      setPasteOpen(false);
      setPasteText("");
      setPasteTitle("");
    } else {
      setPasteOpen(true);
    }
  }

  async function closeRawEditor() {
    if (rawDirty && !(await requestLeave({kinds: ["lecture-raw"], resourceId}))) return;
    setEditorText(rawText);
    setEditorOpen(false);
  }

  async function refreshLectures() {
    if (!(await requestLeave({kinds: ["lecture-raw", "lecture-clean", "lesson-metadata"]}))) return;
    await loadPage(selectedId);
    await onRefresh?.();
  }

  function showLectureList() {
    setMobileDetail(false);
    window.requestAnimationFrame(() => {
      if (listPaneRef.current) listPaneRef.current.scrollTop = listScroll.current;
    });
  }

  async function detectPoints() {
    setEmphasisOpen(true);
  }

  async function prepareEmphasis(): Promise<string> {
    if (!detail) throw new Error(t("subjectWorkbench.actionFailed"));
    if (writeInFlight.current) throw new Error(t("subjectWorkbench.saving"));
    writeInFlight.current = true;
    onWriteBusyChange?.(true);
    try {
      if (preview) await savePreview();
      return (await client.getLecture(detail.lecture.lecture_id)).lecture.revision;
    } finally {
      writeInFlight.current = false;
      onWriteBusyChange?.(false);
    }
  }

  const counts = useMemo(() => cleanPreviewCounts(preview?.blocks ?? []), [preview]);
  const currentImport = detail?.lecture.import_state ?? "not_imported";
  const cleanActive = jobIsActive(cleanJob);
  const importActive = jobIsActive(importJob);
  const sourceRows = (page?.available_sources ?? []).filter(source => !navigation || !source.registered_lecture_id);

  return (
    <div className="space-y-4" data-testid="lecture-workspace">
      <section className="rounded-xl border border-[var(--border)] bg-[var(--card)] p-3 sm:p-4">
        <div className="flex flex-col gap-2 sm:flex-row sm:items-start">
          <div className="min-w-0 sm:flex-1">
            <h2 className="text-base font-semibold">{t(navigation ? "subjectLessons.title" : "subjectWorkbench.classroomTitle")}</h2>
            <p className="mt-0.5 text-xs text-[var(--muted-foreground)]">{t(navigation ? "subjectLessons.hint" : "subjectWorkbench.classroomHint")}</p>
          </div>
          <div className="flex flex-wrap gap-2">
            <button
              type="button"
              onClick={() => void togglePaste()}
              disabled={!page}
              aria-expanded={pasteOpen}
              className="inline-flex items-center gap-1.5 rounded-md border border-[var(--border)] px-3 py-1.5 text-sm hover:bg-[var(--muted)] disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]"
              data-testid="toggle-paste-lecture"
            >
              <ListChecks size={14} aria-hidden />
              {t("subjectWorkbench.pasteLecture")}
            </button>
            <button
              type="button"
              onClick={() => void refreshLectures()}
              disabled={busy === "lectures"}
              className="rounded-md border border-[var(--border)] px-3 py-1.5 text-sm hover:bg-[var(--muted)] disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]"
              data-testid="refresh-lectures"
            >
              {t("subjectWorkbench.refresh")}
            </button>
          </div>
        </div>
        <div className="mt-3">
          <AsrJobPanel
            request={apiFetch}
            subjectId={subjectId}
            title={t("subjectWorkbench.recordingUploadTitle")}
            label={t("subjectWorkbench.recordingUploadLabel")}
            onCompleted={() => {
              // ASR completion refreshes the source list; it must not reload
              // a lecture editor the user is changing while ASR runs.
              if (!selectedIdRef.current) setMobileDetail(true);
              void loadPage(selectedIdRef.current, null, null, false, true);
            }}
          />
        </div>
        {pasteOpen && (
          <div className="mt-3 rounded-lg border border-dashed border-[var(--border)] bg-[var(--background)]/40 p-3" data-testid="paste-lecture-form">
            <div className="flex flex-wrap items-center gap-2">
              <div className="text-sm font-medium">{t("subjectWorkbench.pasteLecture")}</div>
              <span className="text-[11px] text-[var(--muted-foreground)]">{t("subjectWorkbench.pasteLectureHint")}</span>
              <button type="button" onClick={() => void togglePaste()} className="ml-auto rounded border border-[var(--border)] px-2 py-1 text-xs hover:bg-[var(--muted)]">{t("subjectWorkbench.cancel")}</button>
            </div>
            <input
              value={pasteTitle}
              onChange={event => setPasteTitle(event.target.value)}
              placeholder={t("subjectWorkbench.pasteTitlePlaceholder")}
              className="mt-2 w-full rounded-md border border-[var(--border)] bg-transparent px-3 py-1.5 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]"
              data-testid="paste-lecture-title"
            />
            <textarea
              value={pasteText}
              onChange={event => setPasteText(event.target.value)}
              placeholder={t("subjectWorkbench.pasteTextPlaceholder")}
              rows={4}
              className="mt-2 w-full rounded-md border border-[var(--border)] bg-transparent px-3 py-1.5 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]"
              data-testid="paste-lecture-text"
            />
            <button type="button" onClick={() => void registerPaste()} disabled={!page || !pasteText.trim() || busy === "register"} className="mt-2 rounded-md bg-[var(--primary)] px-3 py-1.5 text-sm text-[var(--primary-foreground)] disabled:opacity-50" data-testid="register-paste-lecture">
              {busy === "register" ? t("subjectWorkbench.saving") : t("subjectWorkbench.registerPaste")}
            </button>
          </div>
        )}
        {(error || notice) && (
          <div className={`mt-2 text-sm ${error ? "text-red-700 dark:text-red-300" : "text-emerald-700 dark:text-emerald-300"}`} role="status" data-testid="lecture-message">
            {error || notice}
          </div>
        )}
      </section>

      {lessonContent}
      <div className="grid min-w-0 gap-4 lg:grid-cols-[minmax(0,0.85fr)_minmax(0,1.65fr)]">
        <div ref={listPaneRef} className={`min-w-0 space-y-4 ${mobileDetail ? "hidden lg:block" : "block"}`} data-testid="lecture-list-pane">
          {navigation ?? <div className="rounded-xl border border-[var(--border)] bg-[var(--card)] p-3 sm:p-4" data-testid="lecture-registered-list">
            <div className="flex items-center gap-2">
              <div className="text-sm font-medium">{t("subjectWorkbench.registeredLectures")}</div>
              <span className="rounded-full bg-[var(--muted)] px-1.5 text-[10px] text-[var(--muted-foreground)]">{page?.items.length ?? 0}</span>
            </div>
            <div className="mt-2 space-y-2">
              {(page?.items ?? []).map(lecture => (
                <button
                  key={lecture.lecture_id}
                  type="button"
                  onClick={() => void selectLecture(lecture.lecture_id)}
                  className={`w-full rounded-lg border p-2 text-left text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)] ${selectedId === lecture.lecture_id ? "border-[var(--primary)]/60 bg-[var(--primary)]/10" : "border-transparent hover:border-[var(--border)] hover:bg-[var(--muted)]"}`}
                  data-testid="registered-lecture"
                  data-lecture-id={lecture.lecture_id}
                >
                  <span className="block truncate font-medium">{lecture.title}</span>
                  <span className="mt-0.5 block text-xs text-[var(--muted-foreground)]">
                    {t(`subjectWorkbench.source${lecture.origin === "asr" ? "Asr" : lecture.origin === "legacy" ? "Legacy" : "Paste"}`)} · {t(IMPORT_LABEL_KEYS[lecture.import_state] ?? "subjectWorkbench.importNotImported")}
                  </span>
                </button>
              ))}
              {page && page.items.length === 0 && <div className="text-xs text-[var(--muted-foreground)]">{t("subjectWorkbench.noRegisteredLectures")}</div>}
            </div>
            {page?.next_cursor && (
              <button type="button" onClick={() => void loadPage(selectedId, page.next_cursor, null, true)} className="mt-2 rounded border px-2 py-1 text-xs">
                {t("subjectWorkbench.loadMore")}
              </button>
            )}
          </div>}

          <details className="rounded-xl border border-[var(--border)] bg-[var(--card)] p-3 sm:p-4" data-testid="lecture-source-list">
            <summary className="flex cursor-pointer list-none items-center gap-2 text-sm font-medium">
              <History size={14} aria-hidden />
              {t(navigation ? "subjectLessons.unregistered" : "subjectWorkbench.sourceHistory")}
              <span className="rounded-full bg-[var(--muted)] px-1.5 text-[10px] font-normal text-[var(--muted-foreground)]">{sourceRows.length}</span>
            </summary>
            <div className="mt-2 space-y-2">
              {sourceRows.map(source => (
                <div key={source.source_id} className="rounded-lg border border-[var(--border)] p-2 text-sm" data-testid="lecture-source">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="min-w-0 flex-1">
                      <span className="block truncate font-medium">{source.title}</span>
                      <span className="mt-0.5 block truncate text-xs text-[var(--muted-foreground)]">{source.file_name}</span>
                    </span>
                    <span className="rounded-full bg-[var(--muted)] px-1.5 py-0.5 text-[10px]">
                      {t(source.origin === "asr" ? "subjectWorkbench.sourceAsr" : "subjectWorkbench.sourceLegacy")}
                    </span>
                    {!source.available && (
                      <span className="text-[11px] text-amber-700 dark:text-amber-300">
                        {t(source.reason === "source_missing" ? "subjectWorkbench.sourceMissing" : "subjectWorkbench.sourceChanged")}
                      </span>
                    )}
                    {source.registered_lecture_id ? (
                      <button type="button" onClick={() => void selectLecture(source.registered_lecture_id!)} className="rounded border px-2 py-0.5 text-xs">
                        {t("subjectWorkbench.openLecture")}
                      </button>
                    ) : (
                      <button type="button" onClick={() => void registerSource(source)} disabled={!source.available || busy === "register"} className="rounded bg-[var(--primary)] px-2 py-0.5 text-xs text-[var(--primary-foreground)] disabled:opacity-40" data-testid="register-lecture-source">
                        {t("subjectWorkbench.selectSource")}
                      </button>
                    )}
                  </div>
                </div>
              ))}
              {page && sourceRows.length === 0 && <div className="text-xs text-[var(--muted-foreground)]">{t("subjectWorkbench.noSources")}</div>}
            </div>
            {page?.sources_next_cursor && (
              <button type="button" onClick={() => void loadPage(selectedId, null, page.sources_next_cursor, true)} className="mt-2 rounded border border-[var(--border)] px-2 py-1 text-xs hover:bg-[var(--muted)]">
                {t("subjectWorkbench.loadMore")}
              </button>
            )}
          </details>
        </div>

        <div className={`min-w-0 space-y-4 ${mobileDetail ? "block" : "hidden lg:block"}`} data-testid="lecture-detail-pane">
          {!detail && <div className="rounded-xl border border-dashed border-[var(--border)] bg-[var(--card)] p-8 text-center text-sm text-[var(--muted-foreground)]">{busy === "lectures" || busy === "detail" || mobileDetail ? t("subjectWorkbench.loadingLectures") : t("subjectWorkbench.selectLectureHint")}</div>}
          {detail && (
            <div className="rounded-xl border border-[var(--border)] bg-[var(--card)] p-3 sm:p-4" data-testid="lecture-detail">
              <button
                type="button"
                onClick={showLectureList}
                className="mb-2 inline-flex items-center gap-1 rounded-md border border-[var(--border)] px-2 py-1 text-xs hover:bg-[var(--muted)] lg:hidden"
                data-testid="lecture-back-to-list"
              >
                <ArrowLeft size={13} aria-hidden />
                {t("subjectWorkbench.backToLectureList")}
              </button>
              <div className="flex flex-wrap items-start gap-2">
                <div className="min-w-0 flex-1">
                  <div className="text-base font-semibold" data-testid="lecture-title">{detail.lecture.title}</div>
                  <div className="mt-1 text-xs text-[var(--muted-foreground)]">
                    {t(detail.lecture.origin === "asr" ? "subjectWorkbench.sourceAsr" : detail.lecture.origin === "legacy" ? "subjectWorkbench.sourceLegacy" : "subjectWorkbench.sourcePaste")}
                    {" · "}{t(IMPORT_LABEL_KEYS[currentImport] ?? "subjectWorkbench.importNotImported")}
                    {" · "}{detail.raw.time_accuracy === "chunk" ? t("subjectWorkbench.chunkTimeOnly") : t("subjectWorkbench.noSentenceTime")}
                  </div>
                </div>
                <button
                  type="button"
                  onClick={() => { if (editorOpen) void closeRawEditor(); else setEditorOpen(true); }}
                  className="rounded border border-[var(--border)] px-3 py-1 text-xs hover:bg-[var(--muted)]"
                  data-testid="toggle-raw-editor"
                >
                  {editorOpen ? t("subjectWorkbench.cancel") : t("subjectWorkbench.editRaw")}
                </button>
              </div>
              {!detail.source.available && (
                <div className="mt-2 rounded-md border border-amber-400/50 bg-amber-500/10 p-2 text-xs text-amber-900 dark:text-amber-200">
                  {t(detail.source.reason === "source_missing" ? "subjectWorkbench.sourceMissing" : "subjectWorkbench.sourceChanged")}
                </div>
              )}

              <section className="mt-3" data-testid="lecture-raw-section">
                <h3 className="text-xs font-medium text-[var(--muted-foreground)]">{t("subjectWorkbench.rawTranscript")}</h3>
                {editorOpen ? (
                  <div className="mt-1.5" data-testid="raw-editor">
                    <div className="text-xs text-[var(--muted-foreground)]">{t("subjectWorkbench.editRawHint")}</div>
                    <textarea value={editorText} onChange={event => setEditorText(event.target.value)} rows={12} className="mt-2 w-full rounded-md border border-[var(--border)] bg-transparent p-2 font-mono text-xs focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]" data-testid="raw-editor-text" />
                    <div className="mt-2 flex flex-wrap gap-2">
                      <button type="button" onClick={() => void saveRaw()} disabled={busy === "raw"} className="rounded-md bg-[var(--primary)] px-3 py-1.5 text-sm text-[var(--primary-foreground)] disabled:opacity-50" data-testid="save-raw-revision">
                        {busy === "raw" ? t("subjectWorkbench.saving") : t("subjectWorkbench.saveRaw")}
                      </button>
                      <button type="button" onClick={() => void closeRawEditor()} className="rounded-md border border-[var(--border)] px-3 py-1.5 text-sm hover:bg-[var(--muted)]">{t("subjectWorkbench.cancel")}</button>
                    </div>
                  </div>
                ) : (
                  <pre className="mt-1.5 max-h-72 max-w-full overflow-auto whitespace-pre-wrap break-words rounded-lg bg-[var(--muted)] p-3 text-xs" data-testid="lecture-raw-text">{rawText}</pre>
                )}
              </section>

              <div className="mt-3 flex flex-wrap gap-2">
                <button type="button" onClick={() => void startClean()} disabled={cleanActive || busy === "clean" || !detail.raw.available} className="rounded-md bg-[var(--primary)] px-4 py-1.5 text-sm text-[var(--primary-foreground)] disabled:opacity-50" data-testid="import-to-kb">
                  {cleanActive ? t("subjectWorkbench.cleaning") : preview ? t("subjectWorkbench.recleanLecture") : t("subjectWorkbench.prepareTeachingText")}
                </button>
                {!navigation && <button type="button" onClick={() => void detectPoints()} disabled={Boolean(busy) || !detail.raw.available} className="rounded-md border border-amber-500/60 px-4 py-1.5 text-sm text-amber-800 hover:bg-amber-500/10 disabled:opacity-50 dark:text-amber-200" data-testid="detect-lecture-points">
                  {busy === "detect" ? t("subjectWorkbench.detecting") : t(navigation ? "subjectLessons.extractRecording" : "subjectWorkbench.detectPoints")}
                </button>}
                {cleanActive && (
                  <button type="button" onClick={() => void cancelClean()} className="rounded-md border px-3 py-1.5 text-sm">{t("subjectWorkbench.cancel")}</button>
                )}
                {cleanJob?.can_retry && (
                  <button type="button" onClick={() => void retryClean()} className="rounded-md border border-amber-500/60 px-3 py-1.5 text-sm text-amber-800 hover:bg-amber-500/10 dark:text-amber-200">{t("subjectWorkbench.retryClean")}</button>
                )}
              </div>
              {!navigation && emphasisOpen && <LectureEmphasisPanel key={detail.lecture.lecture_id} client={client} lectureId={detail.lecture.lecture_id}
                beforeStart={prepareEmphasis} onPointsChanged={onPointsChanged} />}
              {navigation && <details key={detail.lecture.lecture_id} className="mt-3 rounded-lg border border-[var(--border)] p-2 text-xs" data-testid="legacy-recording-emphasis" onToggle={event => setEmphasisOpen(event.currentTarget.open)}>
                <summary className="cursor-pointer">{t("subjectLessonSignals.legacyResults")}</summary>
                {emphasisOpen && <LectureEmphasisPanel key={detail.lecture.lecture_id} client={client} lectureId={detail.lecture.lecture_id} beforeStart={prepareEmphasis} onPointsChanged={onPointsChanged} readOnly />}
              </details>}
              {preview && <label className="mt-3 flex flex-wrap items-center gap-2 text-xs">
                {t("subjectWorkbench.lectureIndexMode")}
                <select value={indexMode} data-testid="lecture-index-mode" className="rounded border border-[var(--border)] bg-[var(--card)] p-1"
                  onChange={e => setIndexChoice({id: detail.lecture.lecture_id, mode: e.target.value as LectureIndexMode})}>
                  {(["highlights", "selected_blocks", "full_clean"] as const).map(mode => <option key={mode} value={mode}>{t(`subjectWorkbench.lectureMode_${mode}`)}</option>)}
                </select>
              </label>}
              {editedSelectionInvalid && <p className="mt-2 text-xs text-amber-700 dark:text-amber-300" data-testid="lecture-edited-selection-hint">{t("subjectWorkbench.editedSelectionHint")}</p>}
              {!preview && <div className="mt-2 text-xs text-[var(--muted-foreground)]">{t("subjectWorkbench.cleanFirstHint")}</div>}
              <div className="mt-3 space-y-1 rounded-lg border border-[var(--border)] p-2 text-xs" data-testid="lecture-task-summary">
                {cleanJob && (
                  <div className="flex flex-wrap items-center gap-2" data-testid="clean-job-status">
                    <span className="font-medium">{t("subjectWorkbench.cleanJob")}</span>
                    <span>{jobText(cleanJob, t)}</span>
                    {cleanJob.error && <span className="text-red-700 dark:text-red-300">{cleanJob.error.message}</span>}
                  </div>
                )}
                {importJob && (
                  <div className="flex flex-wrap items-center gap-2" data-testid="import-job-status">
                    <span className="font-medium">{t("subjectWorkbench.importStatus")}</span>
                    <span>{jobText(importJob, t)}</span>
                    {importJob.error && <span className="text-red-700 dark:text-red-300">{importJob.error.message}</span>}
                  </div>
                )}
                {studyJob && (
                  <div className="flex flex-wrap items-center gap-2" data-testid="lecture-study-task-status">
                    <span className="font-medium">{t("subjectWorkbench.studyIndexTask")}</span>
                    <span>{jobText(studyJob, t)}</span>
                    {studyError && <span className="text-red-700 dark:text-red-300">{studyError}</span>}
                    {studyJob.can_retry && (
                      <button type="button" onClick={() => void retryStudy()} disabled={busy === "study-retry"} className="rounded border border-amber-500/60 px-2 py-0.5 text-[11px] text-amber-800 hover:bg-amber-500/10 disabled:opacity-50 dark:text-amber-200" data-testid="retry-lecture-study">
                        {t("subjectWorkbench.retryStudy")}
                      </button>
                    )}
                  </div>
                )}
                {!cleanJob && !importJob && !studyJob && <div className="text-[var(--muted-foreground)]">{t("subjectWorkbench.noTasks")}</div>}
              </div>
              {preview && (
                <div className="mt-4 rounded-lg border border-[var(--border)] bg-[var(--background)]/40 p-3" data-testid="clean-preview">
                  <div className="flex flex-wrap items-center gap-2">
                    <div className="text-sm font-medium">{t("subjectWorkbench.cleanPreview")}</div>
                    <span className="text-xs text-[var(--muted-foreground)]">
                      {t("subjectWorkbench.coverage", {processed: preview.coverage.processed, total: preview.coverage.total})}
                    </span>
                    <span className="text-xs text-emerald-700 dark:text-emerald-300">{t("subjectWorkbench.kept", {count: counts.keep})}</span>
                    <span className="text-xs text-red-700 dark:text-red-300">{t("subjectWorkbench.dropped", {count: counts.drop})}</span>
                    <span className="text-xs text-amber-700 dark:text-amber-300">{t("subjectWorkbench.review", {count: counts.review})}</span>
                  </div>
                  <div className="mt-1 text-[11px] text-[var(--muted-foreground)]">{t("subjectWorkbench.speakerUnverified")}</div>
                  {preview.warnings.map((warning, index) => <div key={index} className="mt-1 text-xs text-amber-700 dark:text-amber-300">{warning}</div>)}
                  <div className="mt-3 max-h-80 space-y-1 overflow-auto pr-1" data-testid="clean-preview-blocks">
                    {preview.blocks.map(block => (
                      <label key={block.id} className={`flex cursor-pointer items-start gap-2 rounded-lg border p-2 text-xs ${selectedBlocks.includes(block.id) ? "border-[var(--primary)]/60 bg-[var(--primary)]/10" : "border-[var(--border)]"}`} data-testid="clean-preview-block">
                        <input
                          type="checkbox"
                          checked={selectedBlocks.includes(block.id)}
                          onChange={() => setSelectedBlocks(previous => toggleSelectedBlock(preview.blocks, previous, block.id))}
                          className="mt-0.5"
                          aria-label={t("subjectWorkbench.includeBlock")}
                        />
                        <span className="min-w-0 flex-1">
                          <span className="mb-1 flex flex-wrap gap-1">
                            <span className={`rounded-full px-1.5 py-0.5 text-[10px] ${block.decision === "drop" ? "bg-red-500/15 text-red-700 dark:text-red-300" : block.decision === "review" ? "bg-amber-500/15 text-amber-800 dark:text-amber-200" : "bg-emerald-500/15 text-emerald-700 dark:text-emerald-300"}`}>
                              {t(DECISION_KEYS[block.decision])}
                            </span>
                            <span className="rounded-full bg-[var(--muted)] px-1.5 py-0.5 text-[10px]">{t(REASON_KEYS[block.reason] ?? "subjectWorkbench.reasonTeaching")}</span>
                            <span className="rounded-full bg-[var(--muted)] px-1.5 py-0.5 text-[10px]">{t(`subjectWorkbench.speaker${block.speaker_hint === "teacher" ? "Teacher" : block.speaker_hint === "other" ? "Other" : "Unknown"}`)}</span>
                          </span>
                          <span className="block"><SubjectTextRenderer content={block.text} variant="compact" /></span>
                        </span>
                      </label>
                    ))}
                  </div>
                  <div className="mt-3">
                    <div className="text-xs font-medium">{t("subjectWorkbench.manualEdit")}</div>
                    <div className="text-[11px] text-[var(--muted-foreground)]">{t("subjectWorkbench.manualEditHint")}</div>
                    <textarea value={editedText} onChange={event => { setEditedText(event.target.value); setEditedDirty(true); }} rows={4} className="mt-2 w-full rounded-md border border-[var(--border)] bg-transparent p-2 text-xs focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]" data-testid="clean-edited-text" placeholder={t("subjectWorkbench.manualEditPlaceholder")} />
                  </div>
                  <div className="mt-3 rounded border p-2 text-xs" data-testid="lecture-manual-index-hint">
                    {t('subjectWorkbench.lectureManualIndexHint')}
                    {studyJob && (
                      <div className="mt-1 text-[11px]" data-testid="lecture-study-status">
                        {t("subjectWorkbench.studyImportJob", {status: jobText(studyJob, t)})}
                        {studyError && <span className="ml-2 text-red-700 dark:text-red-300">{studyError}</span>}
                      </div>
                    )}
                    {!studyJob && studyError && <div className="mt-1 text-[11px] text-red-700 dark:text-red-300">{studyError}</div>}
                  </div>
                  <div className="mt-3 flex flex-wrap gap-2">
                    <button type="button" onClick={() => void run("save", async () => { await savePreview(); await refreshSelected(); })} disabled={busy === "save" || busy === "import"} className="rounded-md border border-[var(--border)] px-3 py-1.5 text-sm hover:bg-[var(--muted)] disabled:opacity-50" data-testid="save-clean-revision">
                      {busy === "save" ? t("subjectWorkbench.saving") : t("subjectWorkbench.saveDraft")}
                    </button>
                    <button type="button" onClick={() => void confirmImport()} disabled={busy === "import" || cleanActive} className="rounded-md bg-[var(--primary)] px-4 py-1.5 text-sm text-[var(--primary-foreground)] disabled:opacity-50" data-testid="confirm-import-lecture">
                      {busy === "import" ? t("subjectWorkbench.importing") : t("subjectWorkbench.confirmImport")}
                    </button>
                  </div>
                </div>
              )}
              {importJob && (
                <div className="mt-3 rounded-lg border border-[var(--border)] bg-[var(--background)]/40 p-3 text-xs" data-testid="lecture-import-status">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-medium">{t("subjectWorkbench.importStatus")}</span>
                    <span>{t(IMPORT_LABEL_KEYS[currentImport] ?? "subjectWorkbench.importSaved")}</span>
                    <span className="text-[var(--muted-foreground)]">{jobText(importJob, t)}</span>
                    {importJob.error && <span className="text-red-700 dark:text-red-300">{importJob.error.message}</span>}
                    {importJob.can_retry && (
                      <button type="button" onClick={() => void retryImport()} disabled={importActive} className="rounded border border-amber-500/60 px-2 py-0.5 text-xs text-amber-800 hover:bg-amber-500/10 disabled:opacity-50 dark:text-amber-200" data-testid="retry-import-index">
                        {t(importJob.kind === "document_prepare" ? "subjectWorkbench.retryPreparation" : "subjectWorkbench.retryIndexOnly")}
                      </button>
                    )}
                  </div>
                  <div className="mt-1 text-[var(--muted-foreground)]">{t(importJob.kind === "document_prepare" ? "subjectWorkbench.lectureManualIndexHint" : "subjectWorkbench.importHint")}</div>
                </div>
              )}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
