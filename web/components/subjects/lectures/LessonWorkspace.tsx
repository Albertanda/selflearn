"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ArrowDown, ArrowUp, GripVertical, Plus } from "lucide-react";
import { useTranslation } from "react-i18next";

import { apiFetch } from "@/lib/api";
import { safeThrownMessage } from "@/lib/subject-results";
import { reorderLessonMembers, SubjectLessonsClient, type Lesson, type LessonPage, type LessonSource } from "@/lib/subject-lessons";
import { useSubjectDraft } from "@/hooks/useSubjectUiState";
import { useSubjectUi } from "@/components/subjects/SubjectUiContext";
import LectureWorkspace from "./LectureWorkspace";
import LessonEmphasisPanel from "./LessonEmphasisPanel";

const button = "rounded-md border border-[var(--border)] px-2 py-1 text-xs hover:bg-[var(--muted)] disabled:opacity-40 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]";
const input = "w-full min-w-0 rounded-md border border-[var(--border)] bg-[var(--background)] px-2 py-1.5 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]";
const card = "min-w-0 rounded-xl border border-[var(--border)] bg-[var(--card)] p-3 sm:p-4";
type Editor = {id: string | null; revision: string; title: string; date: string; note: string; original: string};

export default function LessonWorkspace({subjectId, onPointsChanged}: {subjectId: string; onPointsChanged: () => void}) {
  const {t} = useTranslation();
  const {requestLeave} = useSubjectUi();
  const client = useMemo(() => new SubjectLessonsClient(apiFetch, subjectId), [subjectId]);
  const [page, setPage] = useState<LessonPage | null>(null);
  const [sources, setSources] = useState<LessonSource[]>([]);
  const [lessonId, setLessonId] = useState<string | null>(null);
  const [lectureId, setLectureId] = useState<string | null>(null);
  const [selectionRequest, setSelectionRequest] = useState(0);
  const [editor, setEditor] = useState<Editor | null>(null);
  const [selectedSources, setSelectedSources] = useState<string[]>([]);
  const [move, setMove] = useState<{lectureId: string; target: string} | null>(null);
  const [confirmDissolve, setConfirmDissolve] = useState(false);
  const [commandBusy, setBusy] = useState(false);
  const [recordingBusy, setRecordingBusy] = useState(false);
  const busy = commandBusy || recordingBusy;
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const sequence = useRef(0);
  const mounted = useRef(true);
  const writing = useRef(false);
  const selectedLessonRef = useRef<string | null>(null);
  const initializedSelection = useRef(false);
  const dragId = useRef<string | null>(null);
  const lesson = page?.items.find(row => row.lesson_id === lessonId) ?? null;
  const sourceMap = useMemo(() => new Map(sources.map(source => [source.lecture_id, source])), [sources]);
  const ungrouped = sources.filter(source => !source.assigned_lesson_id);
  const dirty = Boolean(editor && JSON.stringify([editor.title, editor.date, editor.note]) !== editor.original);
  useSubjectDraft({subjectId, kind: "lesson-metadata", resourceId: editor?.id ?? "new", baseVersion: editor?.revision ?? null}, dirty, t("subjectLessons.draft"));

  const load = useCallback(async (preferredId?: string | null) => {
    const ticket = ++sequence.current;
    setLoading(true);
    try {
      const next = await client.listAll();
      if (!mounted.current || ticket !== sequence.current) return;
      setPage(next.lessons);
      setSources(next.sources.items);
      const link = !initializedSelection.current ? new URLSearchParams(window.location.search) : null;
      const requested = link?.get("lesson") ?? null;
      const current = preferredId === undefined ? selectedLessonRef.current ?? requested : preferredId;
      const selected = next.lessons.items.some(row => row.lesson_id === current) ? current : next.lessons.items[0]?.lesson_id ?? null;
      // Association changes preserve the open recording and its drafts. Only
      // explicit guarded navigation may replace that editor after first load.
      if (!initializedSelection.current) {
        initializedSelection.current = true;
        const requestedRecording = link?.get("lecture");
        const linkedRecording = requestedRecording && next.sources.items.some(source => source.lecture_id === requestedRecording) ? requestedRecording : null;
        setLectureId(linkedRecording ?? next.lessons.items.find(row => row.lesson_id === selected)?.members[0]?.lecture_id ?? null);
        if (linkedRecording) setSelectionRequest(value => value + 1);
      }
      selectedLessonRef.current = selected;
      setLessonId(selected);
    } catch (failure) {
      if (mounted.current && ticket === sequence.current) setError(safeThrownMessage(failure));
    } finally {
      if (mounted.current && ticket === sequence.current) setLoading(false);
    }
  }, [client]);

  useEffect(() => {
    mounted.current = true;
    setPage(null);
    setSources([]);
    setLessonId(null);
    setLectureId(null);
    selectedLessonRef.current = null;
    initializedSelection.current = false;
    setEditor(null);
    setSelectedSources([]);
    setError("");
    void load();
    return () => { mounted.current = false; sequence.current++; };
  }, [load]);

  async function selectLesson(next: Lesson) {
    if (writing.current || recordingBusy) return;
    const nextLecture = next.members[0]?.lecture_id ?? null;
    if (!(await requestLeave({kinds: nextLecture === lectureId ? ["lesson-metadata"] : ["lesson-metadata", "lecture-raw", "lecture-clean"]}))) return;
    selectedLessonRef.current = next.lesson_id;
    setLessonId(next.lesson_id);
    setEditor(null);
    setMove(null);
    setConfirmDissolve(false);
    setSelectedSources([]);
    setLectureId(nextLecture);
  }
  async function selectRecording(id: string) {
    if (writing.current || recordingBusy) return;
    if (!(await requestLeave({kinds: id === lectureId ? ["lesson-metadata"] : ["lesson-metadata", "lecture-raw", "lecture-clean"]}))) return;
    setEditor(null);
    setLectureId(id);
    setSelectionRequest(value => value + 1);
  }
  async function openEditor(target: Lesson | null) {
    if (!(await requestLeave({kinds: ["lesson-metadata"]}))) return;
    const values = [target?.title ?? "", target?.date ?? "", target?.note ?? ""];
    setEditor({id: target?.lesson_id ?? null, revision: target?.revision ?? page?.revision ?? "", title: values[0], date: values[1], note: values[2], original: JSON.stringify(values)});
    setError("");
  }
  async function cancelEditor() {
    if (await requestLeave({kinds: ["lesson-metadata"]})) setEditor(null);
  }
  async function run(task: () => Promise<string | null | void>, success: string) {
    if (writing.current || recordingBusy) return;
    writing.current = true;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      // Invalidate older reads before the mutation so they cannot restore old order.
      sequence.current++;
      const preferred = await task();
      if (!mounted.current) return;
      setNotice(success);
      await load(preferred === undefined ? undefined : preferred);
    } catch (failure) {
      if (mounted.current) setError(safeThrownMessage(failure));
    } finally {
      writing.current = false;
      if (mounted.current) setBusy(false);
    }
  }
  const revisions = (target: Lesson) => ({expectedRevision: target.revision, expectedCollectionRevision: page!.revision});
  async function saveEditor() {
    if (!page || !editor || !editor.title.trim()) return;
    const current = editor;
    await run(async () => {
      const fields = {title: current.title, date: current.date || null, note: current.note};
      const result = current.id
        ? await client.update(current.id, {...fields, expectedRevision: current.revision, expectedCollectionRevision: page.revision})
        : await client.create({...fields, expectedRevision: current.revision});
      setEditor(null);
      return result.lesson?.lesson_id;
    }, t("subjectLessons.saved"));
  }
  async function reorder(id: string, targetIndex: number) {
    if (!lesson || !page || busy) return;
    const ids = lesson.members.map(member => member.lecture_id);
    const ordered = reorderLessonMembers(ids, id, targetIndex);
    if (ordered.every((value, index) => value === ids[index])) return;
    await run(async () => { await client.reorder(lesson.lesson_id, ordered, revisions(lesson)); }, t("subjectLessons.orderSaved"));
  }
  async function refresh() {
    setEditor(null);
    setSelectedSources([]);
    setMove(null);
    setConfirmDissolve(false);
    setError("");
    await load();
  }

  const navigation = <div className="space-y-4">
    <section className={card} data-testid="lesson-list">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-sm font-semibold">{t("subjectLessons.lessons")}</h3>
        <button type="button" className={button} onClick={() => void openEditor(null)} disabled={!page || busy} data-testid="create-lesson"><Plus size={13} className="mr-1 inline" aria-hidden />{t("subjectLessons.create")}</button>
      </div>
      {page?.projection_only && <p className="mt-2 text-xs text-[var(--muted-foreground)]" data-testid="lesson-projection-note">{t("subjectLessons.projection")}</p>}
      {(error || notice) && <p role={error ? "alert" : "status"} className={`mt-2 break-words text-xs ${error ? "text-red-700 dark:text-red-300" : "text-emerald-700 dark:text-emerald-300"}`} data-testid="lesson-message">{error || notice}</p>}
      {editor && <form className="mt-3 space-y-2 rounded-lg border border-[var(--border)] p-3" data-testid="lesson-editor" onSubmit={event => {event.preventDefault(); void saveEditor();}}>
        <h4 className="text-sm font-medium">{t(editor.id ? "subjectLessons.edit" : "subjectLessons.create")}</h4>
        <label className="block text-xs">{t("subjectLessons.name")}<input className={`${input} mt-1`} disabled={busy} value={editor.title} required maxLength={200} onChange={event => setEditor({...editor, title: event.target.value})} data-testid="lesson-title-input" /></label>
        <label className="block text-xs">{t("subjectLessons.date")}<input className={`${input} mt-1`} type="date" disabled={busy} value={editor.date} onChange={event => setEditor({...editor, date: event.target.value})} data-testid="lesson-date-input" /></label>
        <label className="block text-xs">{t("subjectLessons.note")}<textarea className={`${input} mt-1`} rows={3} maxLength={4000} disabled={busy} value={editor.note} onChange={event => setEditor({...editor, note: event.target.value})} data-testid="lesson-note-input" /></label>
        <p className="text-xs text-[var(--muted-foreground)]">{t("subjectLessons.noteHint")}</p>
        <div className="flex gap-2"><button type="submit" disabled={busy || !editor.title.trim()} className={button} data-testid="save-lesson">{t("subjectLessons.save")}</button><button type="button" disabled={busy} className={button} onClick={() => void cancelEditor()}>{t("subjectWorkbench.cancel")}</button></div>
      </form>}
      <div className="mt-3 space-y-1" data-testid="lecture-registered-list">
        {page?.items.map(row => <button key={row.lesson_id} type="button" onClick={() => void selectLesson(row)} disabled={busy} aria-pressed={row.lesson_id === lessonId} className={`w-full rounded-lg border px-3 py-2 text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)] ${row.lesson_id === lessonId ? "border-[var(--primary)]/60 bg-[var(--primary)]/10" : "border-transparent hover:bg-[var(--muted)]"}`} data-testid="lesson-select" data-lesson-id={row.lesson_id}>
          <span className="block break-words text-sm font-medium">{row.title}</span><span className="text-xs text-[var(--muted-foreground)]">{row.date ? `${row.date} · ` : ""}{t("subjectLessons.recordingCount", {count: row.members.length})}</span>
        </button>)}
        {!page?.items.length && <p className="text-xs text-[var(--muted-foreground)]">{t(loading ? "subjectLessons.loading" : "subjectLessons.empty")}</p>}
      </div>
    </section>
    {lesson && <section className={card} data-testid="lesson-detail" data-lesson-id={lesson.lesson_id} aria-busy={busy}>
      <div className="flex flex-wrap items-start justify-between gap-2"><h3 className="min-w-0 break-words text-sm font-semibold">{lesson.title}</h3><div className="flex flex-wrap gap-1"><button type="button" className={button} disabled={busy} onClick={() => void openEditor(lesson)} data-testid="edit-lesson">{t("subjectLessons.edit")}</button><button type="button" className={button} disabled={busy} onClick={() => setConfirmDissolve(true)} data-testid="dissolve-lesson">{t("subjectLessons.dissolve")}</button></div></div>
      {lesson.date && <p className="mt-1 text-xs text-[var(--muted-foreground)]">{lesson.date}</p>}
      {lesson.note && <p className="mt-2 whitespace-pre-wrap break-words text-xs" data-testid="lesson-note">{lesson.note}</p>}
      {confirmDissolve && <div className="mt-2 rounded-lg border border-amber-500/50 p-2" data-testid="dissolve-lesson-confirm"><p className="text-xs">{t("subjectLessons.dissolveHint")}</p><div className="mt-2 flex gap-2"><button type="button" className={button} disabled={busy} onClick={() => void (async () => {if (!(await requestLeave({kinds: ["lesson-metadata"]}))) return; await run(async () => {await client.dissolve(lesson.lesson_id, revisions(lesson)); setEditor(null); setConfirmDissolve(false); return null;}, t("subjectLessons.dissolved"));})()} data-testid="confirm-dissolve-lesson">{t("subjectLessons.confirmDissolve")}</button><button type="button" className={button} onClick={() => setConfirmDissolve(false)}>{t("subjectWorkbench.cancel")}</button></div></div>}
      <p className="mt-2 text-xs text-[var(--muted-foreground)]">{t("subjectLessons.orderHint")}</p>
      <ol className="mt-2 space-y-2" data-testid="lesson-members">
        {lesson.members.map((member, index) => {
          const source = sourceMap.get(member.lecture_id);
          const title = member.label || source?.title || t("subjectLessons.missingRecording");
          return <li key={member.lecture_id} className="min-w-0 rounded-lg border border-[var(--border)] p-2" draggable={!busy} onDragStart={event => {dragId.current = member.lecture_id; event.dataTransfer.setData("text/plain", member.lecture_id); event.dataTransfer.effectAllowed = "move";}} onDragEnd={() => {dragId.current = null;}} onDragOver={event => {if (dragId.current && !busy) event.preventDefault();}} onDrop={event => {event.preventDefault(); const id = dragId.current; dragId.current = null; if (id && lesson.members.some(row => row.lecture_id === id)) void reorder(id, index);}} data-testid="lesson-member" data-lecture-id={member.lecture_id}>
            <div className="flex min-w-0 items-start gap-1"><GripVertical size={14} aria-hidden className="mt-1 shrink-0 text-[var(--muted-foreground)]" /><button type="button" onClick={() => void selectRecording(member.lecture_id)} disabled={busy || !source} aria-pressed={lectureId === member.lecture_id} className="min-w-0 flex-1 rounded px-1 py-0.5 text-left text-sm hover:bg-[var(--muted)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]" data-testid="registered-lecture" data-lecture-id={member.lecture_id}><span className="break-words font-medium">{index + 1}. {title}</span></button></div>
            {source?.source_file_name && <p className="mt-1 break-words text-xs text-[var(--muted-foreground)]">{source.source_file_name}</p>}
            {source && source.origin !== "paste" && !source.audio_available && source.raw_available && <p className="mt-1 text-xs text-amber-700 dark:text-amber-300">{t("subjectLessons.audioUnavailable")}</p>}
            {(!source || !source.source_available || !source.raw_available) && <p className="mt-1 text-xs text-amber-700 dark:text-amber-300">{t("subjectLessons.sourceUnavailable")}{source?.raw_available ? ` · ${t("subjectLessons.transcriptAvailable")}` : ""}</p>}
            <div className="mt-2 flex flex-wrap items-center gap-1">
              <button type="button" className={button} disabled={busy || index === 0} onClick={() => void reorder(member.lecture_id, index - 1)} aria-label={t("subjectLessons.moveUp", {title})} data-testid="lesson-member-up"><ArrowUp size={13} aria-hidden /></button>
              <button type="button" className={button} disabled={busy || index === lesson.members.length - 1} onClick={() => void reorder(member.lecture_id, index + 1)} aria-label={t("subjectLessons.moveDown", {title})} data-testid="lesson-member-down"><ArrowDown size={13} aria-hidden /></button>
              <button type="button" className={button} disabled={busy || (page?.items.length ?? 0) < 2} onClick={() => setMove({lectureId: member.lecture_id, target: ""})} data-testid="move-lesson-member">{t("subjectLessons.move")}</button>
              <button type="button" className={button} disabled={busy} onClick={() => void run(async () => {await client.remove(lesson.lesson_id, [member.lecture_id], revisions(lesson));}, t("subjectLessons.removed"))} data-testid="remove-lesson-member">{t("subjectLessons.remove")}</button>
            </div>
          </li>;
        })}
      </ol>
      {!lesson.members.length && <p className="mt-2 text-xs text-[var(--muted-foreground)]">{t("subjectLessons.noMembers")}</p>}
      {move && <form className="mt-3 space-y-2 rounded-lg border border-[var(--border)] p-2" onSubmit={event => {event.preventDefault(); const target = page?.items.find(row => row.lesson_id === move.target); if (!target) return; void run(async () => {await client.move({fromLessonId: lesson.lesson_id, toLessonId: target.lesson_id, expectedFromRevision: lesson.revision, expectedToRevision: target.revision, expectedCollectionRevision: page!.revision, lectureId: move.lectureId, position: target.members.length}); setMove(null);}, t("subjectLessons.moved"));}} data-testid="lesson-move-form">
        <label className="block text-xs">{t("subjectLessons.moveTarget")}<select value={move.target} className={`${input} mt-1`} required onChange={event => setMove({...move, target: event.target.value})} data-testid="lesson-move-target"><option value="">{t("subjectLessons.chooseTarget")}</option>{page?.items.filter(row => row.lesson_id !== lesson.lesson_id).map(row => <option key={row.lesson_id} value={row.lesson_id}>{row.title}</option>)}</select></label>
        <div className="flex gap-2"><button type="submit" className={button} disabled={busy || !move.target} data-testid="confirm-move-lesson-member">{t("subjectLessons.confirmMove")}</button><button type="button" className={button} onClick={() => setMove(null)}>{t("subjectWorkbench.cancel")}</button></div>
      </form>}
    </section>}
    <section className={card} data-testid="lesson-ungrouped">
      <h3 className="text-sm font-semibold">{t("subjectLessons.ungrouped")}</h3>
      <p className="mt-1 text-xs text-[var(--muted-foreground)]">{t("subjectLessons.ungroupedHint")}</p>
      <div className="mt-2 space-y-2">{ungrouped.map(source => <div className="flex min-w-0 items-start gap-2 rounded-lg border border-[var(--border)] p-2" key={source.lecture_id} data-testid="ungrouped-recording" data-lecture-id={source.lecture_id}>
        <input type="checkbox" className="mt-1" aria-label={t("subjectLessons.selectRecording", {title: source.title})} checked={selectedSources.includes(source.lecture_id)} disabled={busy || !lesson} onChange={event => setSelectedSources(previous => event.target.checked ? [...previous, source.lecture_id] : previous.filter(id => id !== source.lecture_id))} />
        <button type="button" className="min-w-0 flex-1 rounded text-left text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]" onClick={() => void selectRecording(source.lecture_id)} disabled={busy} data-testid="registered-lecture" data-lecture-id={source.lecture_id}><span className="break-words">{source.title}</span>{!source.source_available && <span className="mt-1 block text-xs text-amber-700 dark:text-amber-300">{t("subjectLessons.sourceUnavailable")}</span>}</button>
      </div>)}</div>
      {!ungrouped.length && <p className="mt-2 text-xs text-[var(--muted-foreground)]">{t("subjectLessons.noUngrouped")}</p>}
      {lesson && ungrouped.length > 0 && <button type="button" disabled={busy || !selectedSources.length} className={`${button} mt-3`} onClick={() => void run(async () => {await client.add(lesson.lesson_id, selectedSources, revisions(lesson)); setSelectedSources([]);}, t("subjectLessons.added"))} data-testid="add-lesson-members">{t("subjectLessons.addSelected", {title: lesson.title})}</button>}
    </section>
  </div>;

  const lessonContent = lesson && page ? <LessonEmphasisPanel key={lesson.lesson_id} subjectId={subjectId} lesson={lesson} collectionRevision={page.revision}
    sources={sources}
    beforeStart={() => requestLeave({kinds: ["lesson-metadata", "lecture-raw", "lecture-clean"]})}
    onOpenRecording={id => void selectRecording(id)} onChanged={onPointsChanged} /> : null;
  return <div data-testid="lesson-workspace"><LectureWorkspace subjectId={subjectId} onPointsChanged={onPointsChanged} navigation={navigation} lessonContent={lessonContent} selectedLectureId={lectureId} selectionRequest={selectionRequest} onLectureSelected={setLectureId} onLecturesChanged={() => void load()} onRefresh={refresh} onWriteBusyChange={setRecordingBusy} /></div>;
}
